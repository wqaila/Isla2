"""烧录防呆（tools/partition_guard.py + scripts/flash_firmware.ps1）的判定测试。

背景：2026-12-04 误把 zjy13 的 flash_args 刷到 0x10000，覆盖了板子上
ai_pet_badge 的分区表，靠刷录前的 16MB 全盘备份才恢复。防呆的价值全在
"不一致时真的拒绝"上，所以这里把判定逻辑逐条锁住。

这些测试**不需要板子、不占串口**：板子分区表用合成的二进制分区表或
假 runner 覆盖，读板子失败也必须表现为拒绝而不是放行。
"""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import partition_guard as pg

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PROJECT_ROOT.parent
ZJY13_CSV = PROJECT_ROOT / "firmware" / "partitions.csv"
BADGE_CSV = REPO_ROOT / "yuanma" / "AI-Pet-Badge-main" / "firmware" / "ai_pet_badge" / "partitions.csv"
FLASH_PS1 = PROJECT_ROOT / "scripts" / "flash_firmware.ps1"


def _encode_table(entries: list[tuple[str, int, int, int, int]]) -> bytes:
    """按 ESP-IDF 分区表格式编码：magic/type/subtype/offset/size/label/flags。"""
    out = bytearray()
    for name, ptype, subtype, offset, size in entries:
        label = name.encode("utf-8")[:16].ljust(16, b"\x00")
        out += struct.pack("<HBBII", pg.ENTRY_MAGIC, ptype, subtype, offset, size)
        out += label
        out += struct.pack("<I", 0)
    return bytes(out)


# ----------------------------------------------------------------------
# 解析
# ----------------------------------------------------------------------


def test_parse_zjy13_csv() -> None:
    layout = pg.parse_partitions_csv(ZJY13_CSV)
    app = layout.primary_app
    assert app is not None
    assert (app.name, app.subtype, app.offset, app.size) == ("factory", "factory", 0x10000, 0x400000)
    assert layout.get("nvs").offset == 0x9000
    assert layout.get("storage").offset == 0x410000


def test_parse_badge_csv_fills_blank_offset() -> None:
    """ai_pet_badge 的 model 分区没写偏移，要按 ESP-IDF 规则顺延。"""
    layout = pg.parse_partitions_csv(BADGE_CSV)
    app = layout.primary_app
    assert app is not None
    assert (app.offset, app.size) == (0x20000, 0x900000)
    model = layout.get("model")
    assert model is not None
    assert model.offset == 0x920000, "factory 结束于 0x920000，model 应顺延到这里"
    assert model.size == 5168 * 1024


def test_parse_size_variants() -> None:
    assert pg.parse_size("0x400000") == 0x400000
    assert pg.parse_size("5168K") == 5168 * 1024
    assert pg.parse_size("4M") == 4 * 1024 * 1024
    assert pg.parse_size("4096") == 4096
    with pytest.raises(pg.GuardError):
        pg.parse_size("")
    with pytest.raises(pg.GuardError):
        pg.parse_size("abc")


def test_parse_csv_rejects_short_row(tmp_path: Path) -> None:
    bad = tmp_path / "partitions.csv"
    bad.write_text("factory, app, factory\n", encoding="utf-8")
    with pytest.raises(pg.GuardError):
        pg.parse_partitions_csv(bad)


def test_parse_csv_missing_file(tmp_path: Path) -> None:
    with pytest.raises(pg.GuardError):
        pg.parse_partitions_csv(tmp_path / "不存在.csv")


def test_parse_csv_ignores_comments_and_flags(tmp_path: Path) -> None:
    csv = tmp_path / "partitions.csv"
    csv.write_text(
        "# 注释行\n"
        "nvs, data, nvs, 0x9000, 0x6000,\n"
        "factory, app, factory, 0x10000, 0x400000,  # 行尾注释\n",
        encoding="utf-8",
    )
    layout = pg.parse_partitions_csv(csv)
    assert [p.name for p in layout.partitions] == ["nvs", "factory"]


def test_parse_bin_roundtrip() -> None:
    data = _encode_table(
        [
            ("nvs", pg.TYPE_DATA, 0x02, 0x9000, 0x6000),
            ("phy_init", pg.TYPE_DATA, 0x01, 0xF000, 0x1000),
            ("factory", pg.TYPE_APP, 0x00, 0x20000, 0x900000),
            ("model", pg.TYPE_DATA, 0x82, 0x920000, 5168 * 1024),
        ]
    )
    layout = pg.parse_partition_table_bin(data, source="fake")
    assert [p.name for p in layout.partitions] == ["nvs", "phy_init", "factory", "model"]
    app = layout.primary_app
    assert app is not None and app.offset == 0x20000
    assert layout.get("model").subtype == "spiffs"


def test_parse_bin_stops_at_padding() -> None:
    data = _encode_table([("factory", pg.TYPE_APP, 0x00, 0x10000, 0x400000)]) + b"\xff" * 64
    layout = pg.parse_partition_table_bin(data, source="fake")
    assert len(layout.partitions) == 1


def test_parse_bin_without_entries_raises() -> None:
    with pytest.raises(pg.GuardError):
        pg.parse_partition_table_bin(b"\xff" * pg.PARTITION_TABLE_SIZE, source="fake")


# ----------------------------------------------------------------------
# 判定
# ----------------------------------------------------------------------


def test_compare_same_layout_is_ok() -> None:
    layout = pg.parse_partitions_csv(ZJY13_CSV)
    assert pg.compare(layout, layout) == []


def test_compare_rejects_cross_project_flash() -> None:
    """把 zjy13 工程刷到跑 ai_pet_badge 的板子上：必须拒绝并给出双方偏移。"""
    target = pg.parse_partitions_csv(ZJY13_CSV)
    board = pg.parse_partitions_csv(BADGE_CSV)
    problems = pg.compare(target, board)
    assert problems, "两套布局不同却判成一致"
    joined = "\n".join(problems)
    assert "应用分区偏移不一致" in joined
    assert "0x10000" in joined and "0x20000" in joined


def test_compare_reports_partition_only_on_board() -> None:
    target = pg.parse_partitions_csv(ZJY13_CSV)
    board = pg.parse_partitions_csv(BADGE_CSV)
    joined = "\n".join(pg.compare(target, board))
    assert "板子有而目标没有的分区" in joined
    assert "model" in joined


def test_compare_detects_size_change(tmp_path: Path) -> None:
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("factory, app, factory, 0x10000, 0x400000,\n", encoding="utf-8")
    b.write_text("factory, app, factory, 0x10000, 0x500000,\n", encoding="utf-8")
    problems = pg.compare(pg.parse_partitions_csv(a), pg.parse_partitions_csv(b))
    assert any("分区 factory 不一致" in p for p in problems)


def test_compare_requires_app_partition(tmp_path: Path) -> None:
    no_app = tmp_path / "noapp.csv"
    no_app.write_text("nvs, data, nvs, 0x9000, 0x6000,\n", encoding="utf-8")
    problems = pg.compare(
        pg.parse_partitions_csv(no_app), pg.parse_partitions_csv(ZJY13_CSV)
    )
    assert any("没有 app 分区" in p for p in problems)


def test_sanity_detects_overlap_and_overflow(tmp_path: Path) -> None:
    csv = tmp_path / "bad.csv"
    csv.write_text(
        "factory, app, factory, 0x10000, 0x400000,\n"
        "storage, data, spiffs, 0x200000, 0x400000,\n",
        encoding="utf-8",
    )
    problems = pg.check_layout_sanity(pg.parse_partitions_csv(csv))
    assert any("重叠" in p for p in problems)

    huge = tmp_path / "huge.csv"
    huge.write_text("factory, app, factory, 0x10000, 0x1000000,\n", encoding="utf-8")
    problems = pg.check_layout_sanity(pg.parse_partitions_csv(huge))
    assert any("超出 Flash 容量" in p for p in problems)


# ----------------------------------------------------------------------
# 读板子
# ----------------------------------------------------------------------


def test_read_board_parses_esptool_output(tmp_path: Path) -> None:
    table = _encode_table([("factory", pg.TYPE_APP, 0x00, 0x20000, 0x900000)])
    seen: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        seen.append(list(cmd))
        Path(cmd[-1]).write_bytes(table)
        return SimpleNamespace(returncode=0, stderr="")

    layout = pg.read_board_partition_table("COM7", "python.exe", runner=fake_runner)
    assert layout.primary_app.offset == 0x20000
    cmd = seen[0]
    assert cmd[1:3] == ["-m", "esptool"]
    assert "read_flash" in cmd
    assert hex(pg.PARTITION_TABLE_OFFSET) in cmd
    assert hex(pg.PARTITION_TABLE_SIZE) in cmd


def test_read_board_failure_raises_instead_of_passing() -> None:
    def fake_runner(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stderr="串口被占用")

    with pytest.raises(pg.GuardError) as exc:
        pg.read_board_partition_table("COM7", "python.exe", runner=fake_runner)
    assert "串口被占用" in str(exc.value)


def test_read_board_without_output_file_raises() -> None:
    def fake_runner(cmd, **kwargs):
        return SimpleNamespace(returncode=0, stderr="")

    with pytest.raises(pg.GuardError):
        pg.read_board_partition_table("COM7", "python.exe", runner=fake_runner)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def test_cli_refuses_mismatch(capsys: pytest.CaptureFixture[str]) -> None:
    rc = pg.main(["--target", str(ZJY13_CSV), "--board-csv", str(BADGE_CSV)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "拒绝烧录" in out
    assert "0x10000" in out and "0x20000" in out


def test_cli_accepts_same_layout(capsys: pytest.CaptureFixture[str]) -> None:
    rc = pg.main(["--target", str(ZJY13_CSV), "--board-csv", str(ZJY13_CSV)])
    assert rc == 0
    assert "可以烧录" in capsys.readouterr().out


def test_cli_requires_board_source(capsys: pytest.CaptureFixture[str]) -> None:
    rc = pg.main(["--target", str(ZJY13_CSV)])
    assert rc == 1
    assert "不能烧录" in capsys.readouterr().err


def test_cli_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    import json

    rc = pg.main(["--target", str(ZJY13_CSV), "--board-csv", str(BADGE_CSV), "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert any(p["name"] == "factory" for p in payload["target"])


# ----------------------------------------------------------------------
# 烧录脚本静态约束
# ----------------------------------------------------------------------


def _ps1_text() -> str:
    return FLASH_PS1.read_text(encoding="utf-8-sig")


def test_ps1_has_utf8_bom() -> None:
    """含中文的 .ps1 必须有 BOM，否则 PowerShell 5.1 会把中文解坏。"""
    head = FLASH_PS1.read_bytes()[:3]
    assert head == b"\xef\xbb\xbf", "flash_firmware.ps1 缺少 UTF-8 BOM"


def test_ps1_runs_guard_before_any_write() -> None:
    text = _ps1_text()
    guard_pos = text.index("partition_guard.py")
    for danger in ("erase-flash", "idf.py -p $Port flash"):
        assert guard_pos < text.index(danger), f"防呆必须在 {danger} 之前"


def test_ps1_refuses_on_mismatch_and_on_failed_check() -> None:
    text = _ps1_text()
    assert "$guardRc -eq 2" in text, "不一致（退出码 2）必须显式拒绝"
    assert "$guardRc -ne 0" in text, "检查失败也必须拒绝，不能当成通过"
    assert "exit 3" in text


def test_ps1_has_dry_run_and_project_switch() -> None:
    text = _ps1_text()
    assert "[switch]$DryRun" in text
    assert "[string]$Project" in text
    assert "防呆检查通过，未编译、未烧录" in text


def test_ps1_has_no_guard_bypass_switch() -> None:
    """防呆不允许有跳过开关：一旦有，事故复现只是时间问题。

    只看 param 块——脚本正文里的 ``Set-ExecutionPolicy ... -Force`` 与防呆无关。
    """
    text = _ps1_text()
    start = text.index("param(")
    param_block = text[start : text.index(")", start)]
    for banned in ("SkipGuard", "NoGuard", "Skip", "Force"):
        assert banned not in param_block, f"param 块里出现了绕过防呆的开关 {banned}"


def test_ps1_restore_is_explicitly_exempt() -> None:
    text = _ps1_text()
    assert "-Restore 不做分区防呆" in text
