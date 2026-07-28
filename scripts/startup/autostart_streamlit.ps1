$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$pythonExe = Join-Path $projectRoot '.venv\Scripts\python.exe'
$appFile = Join-Path $projectRoot 'web\app.py'
$logsDir = Join-Path $projectRoot 'logs\autostart'
$logFile = Join-Path $logsDir 'autostart.log'
$stdoutFile = Join-Path $logsDir 'streamlit.stdout.log'
$stderrFile = Join-Path $logsDir 'streamlit.stderr.log'
$port = 8501

New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
Add-Content -Path $logFile -Value ("[{0}] Autostart invoked" -f (Get-Date).ToString('s')) -Encoding utf8

if (-not (Test-Path $pythonExe)) {
    Add-Content -Path $logFile -Value ("[{0}] Python executable not found: {1}" -f (Get-Date).ToString('s'), $pythonExe) -Encoding utf8
    throw "TradingAgents-CN Python executable not found: $pythonExe"
}

if (-not (Test-Path $appFile)) {
    Add-Content -Path $logFile -Value ("[{0}] Streamlit app not found: {1}" -f (Get-Date).ToString('s'), $appFile) -Encoding utf8
    throw "TradingAgents-CN Streamlit app not found: $appFile"
}

$existingListener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($existingListener) {
    Add-Content -Path $logFile -Value ("[{0}] Port {1} already in use, skipping start" -f (Get-Date).ToString('s'), $port) -Encoding utf8
    exit 0
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$arguments = @(
    '-m', 'streamlit', 'run', 'web\app.py',
    '--server.port', "$port",
    '--server.address', '127.0.0.1',
    '--server.headless', 'true',
    '--server.fileWatcherType', 'none',
    '--browser.gatherUsageStats', 'false'
)

$process = Start-Process -FilePath $pythonExe -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile -PassThru
Add-Content -Path $logFile -Value ("[{0}] Started TradingAgents-CN PID={1}" -f (Get-Date).ToString('s'), $process.Id) -Encoding utf8
