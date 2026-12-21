# Dot-source in PowerShell: . 'D:\xiangmudaima\yuanma\AI-Pet-Badge-main\tools\Enter-Idf.ps1'
$env:IDF_PATH = if ($env:IDF_PATH) { $env:IDF_PATH } else { 'D:\esp\esp-idf-5.5.5' }
$env:IDF_TOOLS_PATH = if ($env:IDF_TOOLS_PATH) { $env:IDF_TOOLS_PATH } else { 'D:\esp\.espressif' }
$env:IDF_PYTHON_ENV_PATH = if ($env:IDF_PYTHON_ENV_PATH) { $env:IDF_PYTHON_ENV_PATH } else { Join-Path $env:IDF_TOOLS_PATH 'python_env\idf5.5_py3.11_env' }
$idfPython = Join-Path $env:IDF_PYTHON_ENV_PATH 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $idfPython)) { throw 'ESP-IDF Python environment is missing.' }
$env:PATH = (Split-Path -Parent $idfPython) + ';' + $env:PATH
if ($env:NO_PROXY) {
    $env:NO_PROXY = (($env:NO_PROXY -split ',') | ForEach-Object {
        if ($_.Trim() -in @('::1/128', '[::1]', '[::1]/128')) { '::1' } else { $_ }
    }) -join ','
}
$previousErrorPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Stop'
    . (Join-Path $env:IDF_PATH 'export.ps1')
} finally {
    $ErrorActionPreference = $previousErrorPreference
}
