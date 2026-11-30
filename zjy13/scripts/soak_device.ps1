# 真机连续多轮基线（soak）一键入口
#
# 前置：服务端已在跑（zjy13 一键启动.bat 或 .\scripts\start_all.ps1），
#       板子在线；本脚本只驱动「模拟一块板子」跑 N 轮并给出判定。
#
# 用法：
#   .\scripts\soak_device.ps1                          # 20 轮，默认阈值
#   .\scripts\soak_device.ps1 -Rounds 50 -Interval 0.5
#   .\scripts\soak_device.ps1 -DumpPcm logs\soak_pcm   # 顺带留样做音色评估
#   .\scripts\soak_device.ps1 -InterruptEvery 5 -ReconnectEvery 10
#
# 退出码：0 通过 / 1 未达标 / 2 前置条件不满足

[CmdletBinding()]
param(
    [int]$Rounds = 20,
    [double]$Interval = 1.0,
    [string]$Url = "ws://127.0.0.1:8765",
    [string]$Wav = "",
    [string]$WavDir = "",
    [string]$Jsonl = "",
    [string]$DumpPcm = "",
    [int]$InterruptEvery = 0,
    [int]$ReconnectEvery = 0,
    [string]$Token = "",
    [double]$RequireCloseRate = 0.95,
    [int]$MaxWatchdogs = 0,
    [int]$MaxSeqErrors = 0,
    [double]$MaxP95E2eMs = 15000,
    [double]$MaxP95FirstAudioMs = 3000,
    [switch]$SkipHealthCheck
)

$ErrorActionPreference = "Stop"
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # 旧控制台不支持时忽略，不影响主流程
}

$root = Split-Path -Parent $PSScriptRoot
$pythonCandidates = @(
    (Join-Path $root ".venv-asr\Scripts\python.exe"),
    (Join-Path $root ".venv\Scripts\python.exe")
)
$python = $pythonCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) {
    Write-Error "找不到 Python 虚拟环境（.venv-asr / .venv）。请先在 zjy13 下创建。"
    exit 2
}

# ---- 前置：服务端健康检查 ----
if (-not $SkipHealthCheck) {
    $u = [Uri]$Url
    $health = "http://{0}:{1}/api/devices/health" -f $u.Host, $u.Port
    try {
        $resp = Invoke-RestMethod -Uri $health -TimeoutSec 3
        Write-Host ("服务端在线：{0}（在线设备 {1}）" -f $health, $resp.active) -ForegroundColor DarkGray
    } catch {
        Write-Host "服务端不可达：$health" -ForegroundColor Red
        Write-Host "请先启动语音链路（zjy13\一键启动.bat 或 .\scripts\start_all.ps1 -BindHost 0.0.0.0），" -ForegroundColor Yellow
        Write-Host "再用 -SkipHealthCheck 跳过检查（例如只测协议时）。" -ForegroundColor Yellow
        exit 2
    }
}

$argList = @(
    "-m", "tools.soak_device",
    "--url", $Url,
    "--rounds", "$Rounds",
    "--interval", "$Interval",
    "--require-close-rate", "$RequireCloseRate",
    "--max-watchdogs", "$MaxWatchdogs",
    "--max-seq-errors", "$MaxSeqErrors",
    "--max-p95-e2e-ms", "$MaxP95E2eMs",
    "--max-p95-first-audio-ms", "$MaxP95FirstAudioMs"
)
if ($Wav) { $argList += @("--wav", $Wav) }
if ($WavDir) { $argList += @("--wav-dir", $WavDir) }
if ($Jsonl) { $argList += @("--jsonl", $Jsonl) }
if ($DumpPcm) { $argList += @("--dump-pcm", $DumpPcm) }
if ($Token) { $argList += @("--token", $Token) }
if ($InterruptEvery -gt 0) { $argList += @("--interrupt-every", "$InterruptEvery") }
if ($ReconnectEvery -gt 0) { $argList += @("--reconnect-every", "$ReconnectEvery") }

Write-Host ("运行：{0} {1}" -f $python, ($argList -join " ")) -ForegroundColor DarkGray
Push-Location $root
try {
    & $python @argList
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}

$detailPath = if ($Jsonl) { $Jsonl } else { "logs\soak_rounds.jsonl" }
switch ($code) {
    0 { Write-Host "基线通过。" -ForegroundColor Green }
    1 { Write-Host ("基线未达标，明细：{0}" -f $detailPath) -ForegroundColor Red }
    default { Write-Host "运行异常（退出码 $code）。" -ForegroundColor Red }
}
exit $code
