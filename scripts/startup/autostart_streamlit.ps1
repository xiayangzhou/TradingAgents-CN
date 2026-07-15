$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$pythonGuiExe = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$pythonExe = if (Test-Path $pythonGuiExe) { $pythonGuiExe } else { Join-Path $projectRoot '.venv\Scripts\python.exe' }
$appFile = Join-Path $projectRoot 'web\app.py'
$logsDir = Join-Path $projectRoot 'logs\autostart'
$logFile = Join-Path $logsDir 'autostart.log'
$port = 8501

if (-not (Test-Path $pythonExe)) {
    throw "Python executable not found: $pythonExe"
}

if (-not (Test-Path $appFile)) {
    throw "App file not found: $appFile"
}

New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
Add-Content -Path $logFile -Value ("[{0}] Autostart invoked" -f (Get-Date).ToString('s'))

$existingListener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($existingListener) {
    Add-Content -Path $logFile -Value ("[{0}] Port {1} already in use, skipping start" -f (Get-Date).ToString('s'), $port)
    exit 0
}

$envFile = Join-Path $projectRoot '.env'
if (Test-Path $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match '^\s*#' -or $line -match '^\s*$') { continue }
        $idx = $line.IndexOf('=')
        if ($idx -lt 1) { continue }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1)
        [System.Environment]::SetEnvironmentVariable($key, $val, 'Process')
    }
}

$existingPythonPath = [System.Environment]::GetEnvironmentVariable('PYTHONPATH', 'Process')
if ([string]::IsNullOrWhiteSpace($existingPythonPath)) {
    [System.Environment]::SetEnvironmentVariable('PYTHONPATH', $projectRoot, 'Process')
} else {
    [System.Environment]::SetEnvironmentVariable('PYTHONPATH', "$projectRoot;$existingPythonPath", 'Process')
}

[System.Environment]::SetEnvironmentVariable('BROWSER', 'none', 'Process')

$arguments = @(
    '-m', 'streamlit', 'run', $appFile,
    '--server.port', "$port",
    '--server.address', 'localhost',
    '--server.headless', 'true',
    '--browser.gatherUsageStats', 'false',
    '--server.fileWatcherType', 'none',
    '--server.runOnSave', 'false'
)

$process = Start-Process -FilePath $pythonExe -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
Add-Content -Path $logFile -Value ("[{0}] Started Streamlit PID={1}" -f (Get-Date).ToString('s'), $process.Id)
