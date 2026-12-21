$ErrorActionPreference = 'Stop'
$wslScript = '/mnt/d/xiangmudaima/artifacts/testing/20261216-connected-r01/start_tts_for_run.sh'
& wsl.exe -d Ubuntu-24.04 -e bash $wslScript
exit $LASTEXITCODE
