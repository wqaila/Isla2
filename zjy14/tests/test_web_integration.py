"""网页整合与一键启动的回归测试。

## 背景（2026-11-26）

用户要求两件事：
1. 把独立控制台（:50100 的自包含页面）的**能力整合进 zjy14 主界面**；
2. 给这个网页做**一键启动**。

本文件锁住三件容易退化的事：

- **能力对齐**：主界面那页必须真有「进度面板 / 逐个服务启动 / 日志 /
  LLM 连通性测试」，不能退化成只能点一下的按钮；
- **冷启动前提**：Vite 必须绑 `127.0.0.1`（默认 `localhost` 在本机会解析成
  ::1，导致脚本与文档里写的 `127.0.0.1:5173` 连不上，实测踩过）；
- **脚本编码**：`.ps1` 必须是 UTF-8 **带 BOM**。PowerShell 5.1 对无 BOM 的
  文件按 GBK 解析，中文注释会凑出多余的括号 → 整段脚本解析失败。
  实测 `start_web.ps1` 就因此报 `Unexpected token '}'`。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

PAGE = WEB / "src" / "pages" / "ServicesPage.tsx"
VITE = WEB / "vite.config.ts"
STYLE = WEB / "src" / "styles-services.css"
API = WEB / "src" / "api" / "launcher.ts"
START_WEB = SCRIPTS / "start_web.ps1"


def _read(p: Path) -> str:
    assert p.is_file(), f"文件缺失: {p}"
    return p.read_text(encoding="utf-8", errors="replace")


def _win_path(p: Path) -> str:
    """把路径转成 Windows 形式（供 powershell.exe 使用）。

    在 WSL 里 pytest 拿到的是 ``/mnt/d/...``，而 Windows 的 powershell.exe
    需要 ``D:\\...``；不转换会变成 ``D:\\mnt\\d\\...`` 从而找不到文件。
    """
    import os

    if os.name == "nt":
        return str(p)
    try:
        r = subprocess.run(
            ["wslpath", "-w", str(p)],
            capture_output=True, text=True, timeout=20, errors="replace",
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return str(p)


def _find_powershell() -> str | None:
    """找 PowerShell。

    WSL 里通常只有 Windows 的 ``powershell.exe``（走 interop），
    所以除了 ``powershell``/``pwsh`` 还要探测 ``.exe`` 后缀的名字。
    """
    for name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        hit = shutil.which(name)
        if hit:
            return hit
    return None


# ======================================================================
# 一、主界面与独立控制台的能力对齐
# ======================================================================


def test_services_page_has_progress_panel() -> None:
    """长任务必须有进度面板（否则「点了没反应」）。"""
    src = _read(PAGE)
    assert "sc-progress" in src, "页面没有进度面板"
    assert "startedAt" in src and "elapsed" in src, "进度面板没有计时"
    assert "sc-progress-fill" in src, "进度条没有填充元素"
    assert _read(STYLE).strip(), "styles-services.css 为空"


@pytest.mark.parametrize(
    "name",
    ["start_web.ps1", "start_launcher.ps1", "stop_tts.ps1", "start_tts.ps1"],
)
def test_ps1_parses_cleanly(name: str) -> None:
    """用 PowerShell 自己的解析器做静态语法校验（不执行脚本）。

    为什么不能只查 BOM：编码正确仍可能有真实语法错误（漏括号、参数拼错）。
    这里调用 .NET 的 Parser，只解析不运行 —— 所以不会拉起任何进程。

    Windows 之外没有 powershell 时跳过。
    """
    ps = _find_powershell()
    if not ps:
        pytest.skip("本机没有 PowerShell，跳过语法校验")

    script = SCRIPTS / name
    assert script.is_file(), f"缺少 {name}"

    # 用 -File 执行一个小检查器：解析目标文件，有错误就返回 1
    win = _win_path(script)
    checker = (
        "$e=$null;$t=$null;"
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{win}',[ref]$t,[ref]$e);"
        "if($e -and $e.Count -gt 0){$e|ForEach-Object{Write-Output $_.Message};exit 1};exit 0"
    )
    r = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command", checker],
        capture_output=True,
        text=True,
        errors="replace",  # 中文系统下 PowerShell 输出是 GBK，不能用严格 UTF-8
        timeout=120,
    )
    assert r.returncode == 0, (
        f"{name} 存在 PowerShell 语法错误（脚本将无法执行）：\n"
        + (r.stdout or "") + (r.stderr or "")
    )


def test_scripts_never_pipe_stdout_of_spawned_services() -> None:
    """启动服务的命令串里不许写 "> log 2>&1"。

    那种写法只重定向了 cmd 内部命令的输出，cmd.exe 自身的句柄仍继承父进程，
    排查时会看到空日志。应改用 Start-Process 的 -RedirectStandardOutput。

    注意：允许脚本**自身**输出到管道（那是调用方的事），这里查的是
    「拉起子进程时」的写法。
    """
    src = _read(START_WEB)
    assert "npm run dev > " not in src, (
        "仍在用命令串重定向启动 npm —— 改用 -RedirectStandardOutput"
    )
    assert "-RedirectStandardOutput $webLog" in src, (
        "npm 启动缺少 Start-Process 的日志重定向"
    )


def test_services_page_covers_all_operations() -> None:
    """四个操作入口都要在：一键启动、全部停止、单服务启动/停止、日志。"""
    src = _read(PAGE)
    for needle in (
        "launcherApi.startAll",
        "launcherApi.stopAll",
        "launcherApi.start(",
        "launcherApi.stop(",
        "launcherApi.log(",
        "launcherApi.llmTest(",
    ):
        assert needle in src, f"主界面缺少操作：{needle}"


def _strip_ts_comments(src: str) -> str:
    """剥掉 // 与 /* */ 注释（近似实现，够用于本文件的断言）。

    为什么需要：页面的**注释里**会引用历史写法（例如
    「早期写法是 `if (!busy) refresh()`」），直接搜字符串会误报。
    """
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def test_services_page_polls_during_busy() -> None:
    """轮询不能因为 busy 被暂停 —— 否则启动期间卡片不更新。"""
    code = _strip_ts_comments(_read(PAGE))
    assert "polling.current" in code, "缺少轮询防叠加保护"
    assert "if (!busy) refresh()" not in code, (
        "轮询在 busy 期间被暂停了：长任务时卡片不会更新，看起来像卡死"
    )


def test_services_page_reports_all_healthy_case() -> None:
    """全部服务本来就健康时，必须明确说「无需启动」。"""
    src = _read(PAGE)
    assert "allSkipped" in src and "本来就健康" in src


def test_offline_state_gives_actionable_command() -> None:
    """启动器不可达时要给出可复制的命令，而不是只报错。"""
    src = _read(PAGE)
    assert "start_web.ps1" in src, "离线提示里没有 start_web.ps1"
    assert "start_launcher.ps1" in src
    assert "sc-cmd" in src, "命令块样式缺失"


def test_launcher_api_never_throws_when_offline() -> None:
    """启动器离线是常态（冷启动），API 层必须返回 online:false 而不是抛异常。"""
    src = _read(API)
    assert "online: false" in src
    assert "LauncherService" in src


# ======================================================================
# 二、Vite 绑定与代理
# ======================================================================


def test_vite_binds_ipv4_loopback() -> None:
    """必须显式绑 127.0.0.1。

    默认 `host="localhost"` 在本机会解析成 ::1，导致
    `http://127.0.0.1:5173` 连不上（脚本/文档都用这个地址）。实测踩过。
    """
    src = _read(VITE)
    assert 'host: "127.0.0.1"' in src, "vite 没有绑 127.0.0.1"


def test_vite_ignores_atomic_save_temp_directories() -> None:
    src = _read(VITE)
    assert '"**/.*.tmpdir"' in src
    assert '"**/.*.tmpdir/**"' in src


def test_vite_proxies_launcher_with_rewrite() -> None:
    """`/launcher/*` 必须代理到启动器，并去掉前缀。

    启动器自身路由是 `/api/*`，页面用的是 `/launcher/api/*`。
    另外 `/launcher` 不能被 `/api` 规则吃掉 —— 顺序也要对。
    """
    src = _read(VITE)
    assert '"/launcher"' in src
    assert "rewrite" in src, "缺少 rewrite：前缀不会被去掉"
    i_launcher = src.index('"/launcher"')
    i_api = src.index('"/api"')
    assert i_launcher < i_api or "target: launcher" in src, (
        "代理顺序/目标不明确，/launcher 可能被 /api 规则误吃"
    )


# ======================================================================
# 三、一键启动脚本
# ======================================================================


# ======================================================================
# 五、双击入口的 .bat：必须是 GBK + CRLF（与 .ps1 的 UTF-8+BOM 相反）
# ======================================================================

BAT_FILES = ["一键启动网页.bat", "一键启动控制台.bat"]


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_uses_crlf(name: str) -> None:
    """cmd.exe 只认 CRLF。

    纯 LF 的 .bat 会被拆错行，`rem` 前缀丢失 —— 注释里的中文就被当成命令
    执行，屏幕刷出一串「'嶅姟鍣...' 不是内部或外部命令」（用户实测）。
    """
    p = SCRIPTS.parent / name
    assert p.is_file(), f"缺少 {name}"
    raw = p.read_bytes()
    pure_lf = raw.count(b"\n") - raw.count(b"\r\n")
    assert pure_lf == 0, f"{name} 有 {pure_lf} 个纯 LF 换行，cmd.exe 会解析错行"
    assert raw.count(b"\r\n") > 0, f"{name} 没有 CRLF 换行"


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_is_gbk_without_bom(name: str) -> None:
    """必须是 GBK 编码且**无 BOM**。

    - GBK：cmd.exe 按系统 ANSI 解析字节，UTF-8 会被解成乱码；
    - 无 BOM：BOM 字节会被 cmd 当成命令的一部分，报 '' 不是内部或外部命令。
    """
    p = SCRIPTS.parent / name
    raw = p.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{name} 带 UTF-8 BOM，cmd.exe 会报错"
    try:
        text = raw.decode("gbk")
    except UnicodeDecodeError as exc:  # noqa: F841
        pytest.fail(f"{name} 不是 GBK 编码，cmd.exe 下中文会乱码")
    assert "rem" in text.lower(), f"{name} 结构异常（没有 rem 注释）"


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_sets_936_codepage(name: str) -> None:
    """固定 chcp 936，并**不能**用 chcp 65001（那是 UTF-8，与 GBK 文件冲突）。"""
    text = (SCRIPTS.parent / name).read_bytes().decode("gbk")
    assert "chcp 936" in text, f"{name} 没有固定代码页为 936"
    assert "chcp 65001" not in text, (
        f"{name} 设了 65001 但文件是 GBK，输出会乱码"
    )


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_cds_to_own_dir(name: str) -> None:
    """双击时工作目录是文件所在目录，但保险起见仍要 cd 到脚本目录。"""
    text = (SCRIPTS.parent / name).read_bytes().decode("gbk")
    assert "cd /d" in text and "%~dp0" in text, f"{name} 没有 cd /d %~dp0"


def test_web_batch_opens_browser() -> None:
    batch = (SCRIPTS.parent / "一键启动网页.bat").read_bytes().decode("gbk")
    assert 'start_web.ps1" -OpenBrowser' in batch


def test_launcher_scripts_handle_unavailable_default_port() -> None:
    web = _read(START_WEB)
    console = _read(SCRIPTS / "start_launcher.ps1")
    assert "Find-AvailablePort" in web
    assert '$env:ZJY14_LAUNCHER = "http://127.0.0.1:$LauncherPort"' in web
    assert "sock.bind" in web
    assert "Test-LauncherReady $candidate" in web
    assert "Find-AvailablePort" in console
    assert "sock.bind" in console
    assert "Test-LauncherReady $candidate" in console


def test_start_web_script_exists() -> None:
    assert START_WEB.is_file(), "缺少 scripts/start_web.ps1"


@pytest.mark.parametrize(
    "name",
    ["start_web.ps1", "start_launcher.ps1", "stop_tts.ps1", "start_tts.ps1"],
)
def test_ps1_has_utf8_bom(name: str) -> None:
    """`.ps1` 必须是 UTF-8 **带 BOM**。

    无 BOM 时 PowerShell 5.1 按 ANSI(GBK) 解析 → 中文注释凑出多余括号 →
    `Unexpected token '}'`，整段脚本不执行。
    """
    p = SCRIPTS / name
    assert p.is_file(), f"缺少 {name}"
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), (
        f"{name} 没有 UTF-8 BOM —— PowerShell 5.1 会按 GBK 误读中文注释，"
        "导致解析失败（实测踩过）"
    )


def test_start_web_script_covers_both_services() -> None:
    """脚本要同时管「启动器」和「网页 dev 服务器」。"""
    src = _read(START_WEB)
    assert "launcher\\server.py" in src, "脚本没有启动启动器"
    assert "npm run dev" in src, "脚本没有启动 Vite"
    assert "127.0.0.1:5173" in src or "$webUrl" in src, "脚本没有使用 127.0.0.1"


def test_start_web_script_supports_stop_and_with_services() -> None:
    src = _read(START_WEB)
    assert "[switch]$Stop" in src, "缺少 -Stop"
    assert "[switch]$WithServices" in src, "缺少 -WithServices"
    assert "[switch]$NoBrowser" in src, "缺少 -NoBrowser"


def test_start_web_script_uses_cmd_for_npm() -> None:
    """npm 必须走 cmd：PowerShell 执行策略可能禁止 npm.ps1（本机实测被禁）。"""
    src = _read(START_WEB)
    assert 'cmd.exe' in src or 'cmd /c' in src, (
        "没有通过 cmd 调用 npm —— PowerShell 执行策略会拦截 npm.ps1"
    )


# ======================================================================
# 四、控制台与主界面共用同一套 API（不许各自实现一套启动逻辑）
# ======================================================================


def test_both_uis_hit_same_endpoints() -> None:
    html = (
        Path(__file__).resolve().parent.parent
        / "launcher" / "static" / "index.html"
    )
    standalone = _read(html)
    react = _read(PAGE)
    for ep in ("/api/start-all", "/api/stop-all", "/api/status"):
        assert ep in standalone, f"独立控制台缺少 {ep}"
        # React 侧经 launcher.ts 转发，路径带 /launcher 前缀
        assert ep.split("/api/")[1] in react or ep in _read(API), (
            f"主界面没有对接 {ep}"
        )


def test_service_specs_are_the_single_source_of_truth() -> None:
    """页面不许硬编码服务清单，必须来自 /api/specs 或 /api/status。"""
    src = _read(PAGE)
    assert "services.map" in src, "页面没有按接口返回渲染，疑似硬编码"
    # 端口必须从接口字段渲染，而不是写死一份清单。
    # 注意：页面底部的**说明文字**会提到 :50002 这类端口（那是给人看的文档，
    # 不是数据源），所以这里只断言「渲染用 s.port」。
    assert "s.port" in src, "端口不是取自接口字段 s.port"
    assert "[50001" not in src and "ports = [" not in src, (
        "页面里出现了写死的端口清单"
    )


def test_start_tts_uses_powershell_holder() -> None:
    """start_tts.ps1 必须用「隐藏 powershell 持有 wsl」的方式启动 TTS。

    实测三种写法都失败（进程秒退、日志 0 字节）：
      - `setsid nohup ... &`（WSL2 在会话结束后关掉 VM，进程被带走）
      - `Start-Process wsl.exe -WindowStyle Hidden`
      - `Start-Process wsl.exe`（不带 Hidden）
    可行的是让 powershell 前台持有 wsl。
    """
    # 先剥掉注释：脚本头部会**说明**为什么不用 setsid（那是文档，不是代码）
    src = "\n".join(
        ln for ln in _read(SCRIPTS / "start_tts.ps1").splitlines()
        if not ln.lstrip().startswith("#")
    )
    assert "powershell.exe" in src, "没有用 powershell 作为持有者"
    assert "setsid" not in src, (
        "还在用 setsid —— WSL2 会随会话结束关掉 VM，进程会被一起带走"
    )
    assert 'Start-Process -FilePath "wsl.exe"' not in src, (
        "直接用 Start-Process 起 wsl.exe 实测活不过几秒"
    )


def test_start_tts_writes_sh_with_lf() -> None:
    """写到共享目录的 .sh 必须用 LF —— bash 遇到 CRLF 会报 $'\\r' 找不到命令。"""
    src = _read(SCRIPTS / "start_tts.ps1")
    assert "UTF8Encoding" in src, "写 .sh 时没有显式指定编码/换行"
    assert '-join "`n"' in src, "没有用 LF 拼接脚本行"


def test_services_page_shows_wsl_unavailable_banner() -> None:
    """WSL 不可用时页面要提前给提示 + 可执行脚本，而不是让用户反复点失败。"""
    src = _read(PAGE)
    assert "wsl_available" in _read(API), "LauncherStatus 缺少 wsl_available"
    assert "wslOk" in src, "页面没有消费 wsl_available"
    assert "start_tts.ps1" in src, "提示里没有 start_tts.ps1"
    assert "stop_tts.ps1" in src, "提示里没有 stop_tts.ps1"
