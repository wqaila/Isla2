@echo off
REM ============================================================
REM  Continuous multi-turn soak baseline (zjy13)
REM
REM  ASCII-only on purpose: cmd reads .bat with the OEM code page.
REM  All Chinese messages live in scripts\soak_device.ps1 (UTF-8 BOM).
REM
REM  Usage:
REM    double-click this file, or
REM    soak_device.bat -Rounds 50 -Interval 0.5
REM    soak_device.bat -DumpPcm logs\soak_pcm -InterruptEvery 5
REM ============================================================

cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
title Soak Baseline

powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\soak_device.ps1" %*

set RC=%ERRORLEVEL%
echo.
if "%RC%"=="0" (
  echo [Soak] PASSED
) else if "%RC%"=="2" (
  echo [Soak] PRECONDITION FAILED - start the voice server first
) else (
  echo [Soak] FAILED - see the report above and logs\soak_rounds.jsonl
)
pause
exit /b %RC%
