<#
.SYNOPSIS
    Stop all Smart-Truck services started by start.ps1.

.DESCRIPTION
    Reads scripts/.pids.json and stops the recorded Backend, ML, and Frontend
    processes (and their child processes). As a safety net it also frees the
    known ports (8085, 8001, 5175) in case a service was started another way
    or a PID was recycled.

.EXAMPLE
    ./scripts/stop.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'SilentlyContinue'

$PidFile = Join-Path $PSScriptRoot '.pids.json'

# Ports come from the project-root .env (same source as start.ps1), so the
# safety-net port cleanup always targets whatever ports are actually in use.
$RepoRoot = Split-Path -Parent $PSScriptRoot
$envVars  = @{}
$envFile  = Join-Path $RepoRoot '.env'
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)=(.*)$') { $envVars[$matches[1].Trim()] = $matches[2].Trim() }
    }
}
function Get-EnvPort($key, $default) {
    if ($envVars.ContainsKey($key) -and $envVars[$key]) { [int]$envVars[$key] } else { $default }
}
$Ports = @(
    (Get-EnvPort 'API_PORT' 8090),
    (Get-EnvPort 'ML_SERVICE_PORT' 8001),
    (Get-EnvPort 'FRONTEND_PORT' 5175)
)

function Stop-Tree($processId, $label) {
    $proc = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if (-not $proc) { return }
    # Kill children first (npm spawns node; uvicorn --reload spawns a worker).
    Get-CimInstance Win32_Process -Filter "ParentProcessId=$processId" |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
    Write-Host ("Stopped {0} (pid {1})" -f $label, $processId) -ForegroundColor Yellow
}

# --- Stop by recorded PID ----------------------------------------------------
if (Test-Path $PidFile) {
    $pids = Get-Content $PidFile -Raw | ConvertFrom-Json
    Stop-Tree $pids.backend  'Backend API'
    Stop-Tree $pids.ml       'ML Service'
    Stop-Tree $pids.frontend 'Frontend'
    Remove-Item $PidFile -ErrorAction SilentlyContinue
} else {
    Write-Host 'No scripts/.pids.json found — falling back to port cleanup.' -ForegroundColor DarkGray
}

# --- Safety net: free known ports -------------------------------------------
foreach ($port in $Ports) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host ("Freed port {0} (pid {1})" -f $port, $c.OwningProcess) -ForegroundColor Yellow
    }
}

Write-Host 'All Smart-Truck services stopped.' -ForegroundColor Green
