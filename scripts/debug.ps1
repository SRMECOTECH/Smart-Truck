<#
.SYNOPSIS
    Run a single Smart-Truck service in the FOREGROUND for debugging.

.DESCRIPTION
    Unlike start.ps1 (which launches services hidden and redirects output to
    log files), this runs one service directly in your current terminal so you
    see every log line and full tracebacks live as they happen — including
    startup/database errors that start.ps1 hides.

    It also forces LOG_LEVEL=DEBUG and uvicorn --log-level debug so you get the
    maximum detail, and reads ports from the project-root .env (API_PORT /
    ML_SERVICE_PORT / FRONTEND_PORT) with the same defaults as start.ps1.

    Press Ctrl+C to stop.

.PARAMETER Service
    Which service to run: backend (default), ml, or frontend.

.EXAMPLE
    ./scripts/debug.ps1              # backend in foreground, DEBUG logging
    ./scripts/debug.ps1 ml           # ML service in foreground
    ./scripts/debug.ps1 frontend     # Vite dev server in foreground
#>
[CmdletBinding()]
param(
    [ValidateSet('backend', 'ml', 'frontend')]
    [string]$Service = 'backend'
)

$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPy   = Join-Path $RepoRoot '.venv\Scripts\python.exe'

# --- Read ports from .env (fallback to start.ps1 defaults) -------------------
$envVars = @{}
$envFile = Join-Path $RepoRoot '.env'
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)=(.*)$') {
            $envVars[$matches[1].Trim()] = $matches[2].Trim()
        }
    }
}
function Get-Port($key, $default) {
    if ($envVars.ContainsKey($key) -and $envVars[$key]) { $envVars[$key] } else { $default }
}
$apiPort = Get-Port 'API_PORT' '8090'
$mlPort  = Get-Port 'ML_SERVICE_PORT' '8001'
$fePort  = Get-Port 'FRONTEND_PORT' '5175'

# Max-detail logging for the Python services.
$env:LOG_LEVEL = 'DEBUG'

function Write-Banner($msg) { Write-Host "==> $msg  (Ctrl+C to stop)" -ForegroundColor Cyan }

switch ($Service) {
    'backend' {
        Write-Banner "Backend API on :$apiPort  [FOREGROUND / DEBUG]"
        Push-Location $RepoRoot
        try {
            & $VenvPy -m uvicorn backend.app.main:app `
                --host 0.0.0.0 --port $apiPort --reload --log-level debug
        } finally { Pop-Location }
    }
    'ml' {
        Write-Banner "ML Service on :$mlPort  [FOREGROUND / DEBUG]"
        Push-Location $RepoRoot
        try {
            & $VenvPy -m uvicorn ml_service.app.main:app `
                --host 0.0.0.0 --port $mlPort --reload --log-level debug
        } finally { Pop-Location }
    }
    'frontend' {
        Write-Banner "Frontend (Vite) on :$fePort  [FOREGROUND]"
        $FrontendDir = Join-Path $RepoRoot 'frontend'
        Push-Location $FrontendDir
        try { npm run dev } finally { Pop-Location }
    }
}
