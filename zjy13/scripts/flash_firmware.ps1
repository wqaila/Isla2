# 烧录 ESP32-S3 固件
#
# 用法：
#   .\scripts\flash_firmware.ps1 -Port COM7
#   .\scripts\flash_firmware.ps1 -Port COM7 -Build      # 先编译再烧
#   .\scripts\flash_firmware.ps1 -Port COM7 -Erase      # 擦除后烧（干净）
#   .\scripts\flash_firmware.ps1 -Restore               # 刷回原厂固件
#   .\scripts\flash_firmware.ps1 -DryRun                # 只做防呆检查，不编译不烧录
#   .\scripts\flash_firmware.ps1 -Project <工程目录>     # 烧另一套工程（默认 zjy13/firmware）
#   .\scripts\flash_firmware.ps1 -BoardPartitions <csv> # 离线比对：不读板子，直接给板子布局
#
# 注意：不给 -BoardPartitions 时，防呆会用 esptool 读一次板子 0x8000 的分区表，
#       因此会占用串口；只想做离线检查就一定要带 -BoardPartitions。
#
# 重要：烧录会**整片覆盖**原有固件（ai_pet_badge）。
#       原固件已备份在 backup/esp32/，用 -Restore 可随时还原。
#
# 防呆（2026-12-04 事故后新增）：
#   板上跑的是 yuanma 的 ai_pet_badge（factory@0x20000 / 9MB），
#   而本仓库的 zjy13/firmware 是另一套布局（factory@0x10000 / 4MB）。
#   idf.py flash 会把**目标工程自己的分区表**写到 0x8000，覆盖板子原来的分区表，
#   之后按旧偏移刷写就会把 app 写进错误位置（那次靠 16MB 全盘备份恢复）。
#   所以烧录前先跑 tools/partition_guard.py 比对双方布局：
#     - 不一致 → 打印双方偏移并拒绝执行（退出码 3）
#     - 检查本身失败（读不到板子 / 串口被占用）→ 同样拒绝（退出码 3）
#   只有 -Restore 例外：它整片回写备份镜像，备份里自带分区表。

param(
    [string]$Port = "COM7",
    [switch]$Build,
    [switch]$Erase,
    [switch]$Restore,
    [string]$Backup = "esp32s3_full_16MB_20261028_092303.bin",
    [string]$Project = "",
    [string]$BoardPartitions = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$fw = Join-Path $root "firmware"

$idfTools   = "D:\esp\.espressif"
$idfPath    = "D:\esp\esp-idf-5.5.5"
$exportPs1  = Join-Path $idfPath "export.ps1"

function Write-Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }

# 防呆与读板子都走这个解释器（.venv 里带 esptool）
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

# ---------------------------------------------------------------- 还原
if ($Restore) {
    $bin = Join-Path $root "backup\esp32\$Backup"
    if (-not (Test-Path $bin)) {
        Write-Host "备份不存在: $bin" -ForegroundColor Red
        exit 1
    }
    $size = (Get-Item $bin).Length
    if ($size -ne 16777216) {
        Write-Host "备份大小不是 16MB（实际 $size 字节），拒绝整片回写: $bin" -ForegroundColor Red
        exit 1
    }
    Write-Host "即将整片回写 16MB 原厂固件：$bin" -ForegroundColor Yellow
    Write-Host "这会覆盖当前固件，请确认。" -ForegroundColor Yellow
    Write-Host "（-Restore 不做分区防呆：备份镜像自带分区表，整片回写后布局以备份为准）" -ForegroundColor Yellow

    & $py -m esptool --port $Port --baud 921600 write-flash 0 $bin
    if ($LASTEXITCODE -eq 0) {
        Write-Host "`n还原完成。按 RESET 键重启。" -ForegroundColor Green
    } else {
        Write-Host "`n还原失败，退出码 $LASTEXITCODE" -ForegroundColor Red
        exit $LASTEXITCODE
    }
    exit 0
}

# ---------------------------------------------------------------- 目标工程
if (-not $Project) { $Project = $fw }
if (-not (Test-Path $Project)) {
    Write-Host "目标工程目录不存在: $Project" -ForegroundColor Red
    exit 1
}
$Project = (Resolve-Path $Project).Path
$targetCsv = Join-Path $Project "partitions.csv"
if (-not (Test-Path $targetCsv)) {
    Write-Host "目标工程缺少 partitions.csv: $targetCsv" -ForegroundColor Red
    exit 1
}

# ---------------------------------------------------------------- 防呆
Write-Step "烧录前分区防呆"
$guard = Join-Path $root "tools\partition_guard.py"
if (-not (Test-Path $guard)) {
    Write-Host "缺少防呆脚本: $guard" -ForegroundColor Red
    exit 3
}
if ($BoardPartitions) {
    $guardArgs = @($guard, "--target", $targetCsv, "--board-csv", $BoardPartitions)
} else {
    $guardArgs = @($guard, "--target", $targetCsv, "--port", $Port, "--python", $py)
}
& $py @guardArgs
$guardRc = $LASTEXITCODE
if ($guardRc -eq 2) {
    Write-Host "`n分区布局与板子不一致，已拒绝烧录（未擦除、未写入任何字节）。" -ForegroundColor Red
    Write-Host "确认你要烧的工程：板上跑的是 ai_pet_badge 时，用 -Project 指向它的工程目录。" -ForegroundColor Yellow
    exit 3
}
if ($guardRc -ne 0) {
    Write-Host "`n防呆检查未完成（退出码 $guardRc），已拒绝烧录。" -ForegroundColor Red
    Write-Host "不要绕过检查：先确认串口可用，或用 -BoardPartitions 明确给出板子当前布局。" -ForegroundColor Yellow
    exit 3
}

if ($DryRun) {
    Write-Host "`n-DryRun：防呆检查通过，未编译、未烧录。" -ForegroundColor Green
    exit 0
}

# ---------------------------------------------------------------- 环境
Write-Step "激活 ESP-IDF 5.5.5"
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$env:IDF_TOOLS_PATH = $idfTools
$env:IDF_PATH = $idfPath
& $exportPs1 | Out-Null
if (-not (Get-Command idf.py -ErrorAction SilentlyContinue)) {
    Write-Host "idf.py 不可用，检查 $exportPs1" -ForegroundColor Red
    exit 1
}

# ---------------------------------------------------------------- 编译
if ($Build) {
    Write-Step "编译 $Project"
    Push-Location $Project
    & idf.py build
    $ok = $LASTEXITCODE -eq 0
    Pop-Location
    if (-not $ok) {
        Write-Host "编译失败" -ForegroundColor Red
        exit 1
    }
}

# 默认工程沿用原有的产物检查；换工程时看 idf.py 自己产出的 flasher_args.json
if ($Project -eq (Resolve-Path $fw).Path) {
    $appBin = Join-Path $Project "build\zjy13_voice.bin"
    if (-not (Test-Path $appBin)) {
        Write-Host "未找到固件产物: $appBin`n请先运行 -Build" -ForegroundColor Red
        exit 1
    }
} else {
    $flasherArgs = Join-Path $Project "build\flasher_args.json"
    if (-not (Test-Path $flasherArgs)) {
        Write-Host "目标工程尚未构建（缺少 $flasherArgs）`n请先运行 -Build" -ForegroundColor Red
        exit 1
    }
}

# ---------------------------------------------------------------- 烧录
if ($Erase) {
    Write-Step "擦除整片 Flash"
    Write-Host "擦除后 Wi-Fi 凭据等 NVS 数据会全部丢失。" -ForegroundColor Yellow
    Push-Location $Project
    & idf.py -p $Port erase-flash
    Pop-Location
}

Write-Step "烧录到 $Port"
Push-Location $Project
& idf.py -p $Port flash
$rc = $LASTEXITCODE
Pop-Location

if ($rc -ne 0) {
    Write-Host "`n烧录失败，退出码 $rc" -ForegroundColor Red
    Write-Host "常见原因：串口被占用 / 波特率过高 / 板子未进下载模式" -ForegroundColor Yellow
    Write-Host "  1. 关闭占用 COM 口的程序（串口助手、Arduino IDE、其他 Agent 的 esptool）"
    Write-Host "  2. 按住 BOOT(GPIO0) 再按 RESET，松开 RESET 后松开 BOOT"
    Write-Host "  3. 确认 -Port 与设备管理器里的端口一致"
    exit $rc
}

Write-Step "完成"
Write-Host "查看日志：idf.py -p $Port monitor" -ForegroundColor Green
Write-Host "退出 monitor：Ctrl + ]" -ForegroundColor Green
