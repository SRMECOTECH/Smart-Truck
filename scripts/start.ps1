<#
.SYNOPSIS
    Start all Smart-Truck services locally (Backend API, ML Service, Frontend).

.DESCRIPTION
    - Creates/uses a shared Python virtualenv at repo-root .venv
    - Installs backend + ml_service requirements (first run, or with -Install)
    - Installs frontend npm packages if node_modules is missing
    - Launches the three services and records their PIDs to scripts/.pids.json
    - Writes each service's output to logs/<service>.log

    Services:
        Backend API   http://localhost:8085   (docs: /docs)
        ML Service    http://localhost:8001   (docs: /docs)
        Frontend      http://localhost:5175

.PARAMETER Install
    Force (re)installation of Python and npm dependencies.

.PARAMETER NoReload
    Start uvicorn without --reload (closer to production; lower CPU).

.PARAMETER NoMl
    Skip the ML Service entirely: do not install ml_service requirements
    (scikit-learn, xgboost, lightgbm, torch, ...) and do not launch it.

.EXAMPLE
    ./scripts/start.ps1
    ./scripts/start.ps1 -Install
    ./scripts/start.ps1 -NoMl
#>
[CmdletBinding()]
param(
    [switch]$Install,
    [switch]$NoReload,
    [switch]$NoMl
)

$ErrorActionPreference = 'Stop'

# --- Paths -------------------------------------------------------------------
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvDir  = Join-Path $RepoRoot '.venv'
$LogDir   = Join-Path $RepoRoot 'logs'
$PidFile  = Join-Path $PSScriptRoot '.pids.json'
$VenvPy   = Join-Path $VenvDir 'Scripts\python.exe'

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# --- Ports (single source of truth: project-root .env) -----------------------
# Read API_PORT / ML_SERVICE_PORT / FRONTEND_PORT from .env so changing a port
# is a one-line edit. Falls back to defaults when .env is absent.
$envVars = @{}
$envFile = Join-Path $RepoRoot '.env'
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)=(.*)$') { $envVars[$matches[1].Trim()] = $matches[2].Trim() }
    }
}
function Get-EnvPort($key, $default) {
    if ($envVars.ContainsKey($key) -and $envVars[$key]) { $envVars[$key] } else { $default }
}
$ApiPort = Get-EnvPort 'API_PORT' '8090'
$MlPort  = Get-EnvPort 'ML_SERVICE_PORT' '8001'
$FePort  = Get-EnvPort 'FRONTEND_PORT' '5175'

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

# --- Refuse to start a second copy --------------------------------------------
# uvicorn binds with SO_REUSEADDR, so on Windows a second backend starts fine on
# a port that is already taken, and both run their schedulers. That happened on
# 2026-10-18 (one copy left over from the day before). Stop the old one first.
$busy = @()
foreach ($p in @($ApiPort, $MlPort, $FePort)) {
    $l = @(Get-NetTCPConnection -LocalPort ([int]$p) -State Listen -ErrorAction SilentlyContinue)
    if ($l) { $busy += ("{0} (pid {1})" -f $p, (($l | Select-Object -ExpandProperty OwningProcess) -join ',')) }
}
if ($busy) {
    Write-Host ("Already running on port(s): {0}" -f ($busy -join ', ')) -ForegroundColor Red
    Write-Host 'Run ./scripts/stop.ps1 first, then start again.' -ForegroundColor Red
    exit 1
}

# --- Python virtualenv -------------------------------------------------------
if (-not (Test-Path $VenvPy)) {
    Write-Step 'Creating Python virtualenv (.venv)'
    $py = (Get-Command py -ErrorAction SilentlyContinue)
    if ($py) { & py -3 -m venv $VenvDir } else { & python -m venv $VenvDir }
}

if ($Install -or -not (Test-Path (Join-Path $VenvDir 'Scripts\uvicorn.exe'))) {
    Write-Step 'Installing Python dependencies (backend)'
    & $VenvPy -m pip install --upgrade pip
    & $VenvPy -m pip install -r (Join-Path $RepoRoot 'backend\requirements.txt')
    if (-not $NoMl) {
        Write-Step 'Installing Python dependencies (ml_service)'
        & $VenvPy -m pip install -r (Join-Path $RepoRoot 'ml_service\requirements.txt')
    }
}

# --- Ensure newer backend deps on an existing venv ---------------------------
# The block above only (re)installs on -Install or a fresh venv, so a venv
# created before a dependency was added would miss it. The scheduled ETL API
# sync needs `requests` + `apscheduler`; install backend reqs on demand if
# either is absent. Idempotent and near-instant when already present.
& $VenvPy -c "import apscheduler, requests" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Step 'Installing new backend dependencies (requests, apscheduler)'
    & $VenvPy -m pip install -r (Join-Path $RepoRoot 'backend\requirements.txt')
}

# --- Frontend deps -----------------------------------------------------------
$FrontendDir = Join-Path $RepoRoot 'frontend'
if ($Install -or -not (Test-Path (Join-Path $FrontendDir 'node_modules'))) {
    Write-Step 'Installing frontend npm packages'
    Push-Location $FrontendDir
    npm install
    Pop-Location
}

# --- Launch services ---------------------------------------------------------
# All Python services run from the repo root so absolute imports
# (backend.app.*, ml_service.app.*, config.*) resolve correctly.
$reload = if ($NoReload) { @() } else { @('--reload') }

Write-Step "Starting Backend API on :$ApiPort"
$backend = Start-Process -FilePath $VenvPy `
    -ArgumentList (@('-m','uvicorn','backend.app.main:app','--host','0.0.0.0','--port',$ApiPort) + $reload) `
    -WorkingDirectory $RepoRoot -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir 'backend.log') `
    -RedirectStandardError  (Join-Path $LogDir 'backend.err.log')

$ml = $null
if (-not $NoMl) {
    Write-Step "Starting ML Service on :$MlPort"
    $ml = Start-Process -FilePath $VenvPy `
        -ArgumentList (@('-m','uvicorn','ml_service.app.main:app','--host','0.0.0.0','--port',$MlPort) + $reload) `
        -WorkingDirectory $RepoRoot -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogDir 'ml.log') `
        -RedirectStandardError  (Join-Path $LogDir 'ml.err.log')
} else {
    Write-Step 'Skipping ML Service (-NoMl)'
}

Write-Step "Starting Frontend (Vite) on :$FePort"
$npmCmd = (Get-Command npm.cmd -ErrorAction SilentlyContinue).Source
if (-not $npmCmd) { $npmCmd = 'npm.cmd' }
$frontend = Start-Process -FilePath $npmCmd `
    -ArgumentList @('run','dev') `
    -WorkingDirectory $FrontendDir -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir 'frontend.log') `
    -RedirectStandardError  (Join-Path $LogDir 'frontend.err.log')

# --- Record PIDs -------------------------------------------------------------
$pids = [ordered]@{
    backend  = $backend.Id
    frontend = $frontend.Id
}
if ($ml) { $pids['ml'] = $ml.Id }
$pids | ConvertTo-Json | Set-Content -Path $PidFile -Encoding utf8

Write-Host ''
Write-Host 'Smart-Truck is starting up:' -ForegroundColor Green
Write-Host ("  Backend API   http://localhost:{0}/docs   (pid {1})" -f $ApiPort, $backend.Id)
if ($ml) { Write-Host ("  ML Service    http://localhost:{0}/docs   (pid {1})" -f $MlPort, $ml.Id) }
Write-Host ("  Frontend      http://localhost:{0}        (pid {1})" -f $FePort, $frontend.Id)
Write-Host ''
Write-Host ("Logs: {0}" -f $LogDir) -ForegroundColor DarkGray
Write-Host 'Stop everything with:  ./scripts/stop.ps1' -ForegroundColor DarkGray
