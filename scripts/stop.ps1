<#
.SYNOPSIS
    Stop all Smart-Truck services started by start.ps1.

.DESCRIPTION
    Reads scripts/.pids.json and stops the recorded Backend, ML, and Frontend
    processes together with their FULL descendant tree — uvicorn --reload runs
    the real worker as a grandchild, so stopping only one generation leaves an
    orphan holding the port. As a safety net it also frees the configured ports
    (API_PORT, ML_SERVICE_PORT, FRONTEND_PORT from .env) in case a service was
    started another way, a PID was recycled, or a previous run left an orphan.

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

# Walk the WHOLE descendant tree, deepest-first, and return it *before* anything
# is killed — once a parent dies its children are reparented and can no longer be
# found by ParentProcessId. Only enumerating one generation is how a uvicorn
# --reload worker used to survive every stop: the real worker is a *grandchild*
# (launcher -> reloader -> multiprocessing worker), so it was orphaned rather
# than killed, and kept running its APScheduler jobs and its inherited listening
# socket for days.
function Get-Descendant($processId, $seen) {
    if ($seen.Contains([int]$processId)) { return }
    [void]$seen.Add([int]$processId)
    foreach ($kid in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$processId" -ErrorAction SilentlyContinue |
                       Select-Object -ExpandProperty ProcessId)) {
        Get-Descendant $kid $seen   # grandchildren before children
        $kid
    }
}

# PIDs that must never be walked or killed. 0 = System Idle, 4 = System (whose
# "descendants" include smss.exe and everything under it). A port lookup can
# legitimately return one of these — Get-NetTCPConnection reports 4 for kernel
# owned listeners such as WinRM or file sharing — and the old single
# Stop-Process failed harmlessly there. Recursive force-kill would not.
$ProtectedPids = @(0, 4)

function Stop-Tree($processId, $label) {
    if (-not $processId) { return }
    if ($ProtectedPids -contains [int]$processId) {
        Write-Host ("Refusing to stop {0}: pid {1} is a system process" -f $label, $processId) -ForegroundColor Red
        return
    }
    if ([int]$processId -eq $PID) {
        Write-Host "Refusing to stop this shell's own process tree" -ForegroundColor Red
        return
    }
    $proc = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if (-not $proc) { return }
    $tree = @(Get-Descendant $processId ([System.Collections.Generic.HashSet[int]]::new()))
    foreach ($descendantId in $tree) {
        Stop-Process -Id $descendantId -Force -ErrorAction SilentlyContinue
    }
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
    $extra = if ($tree.Count) { " + {0} descendant(s): {1}" -f $tree.Count, ($tree -join ', ') } else { '' }
    Write-Host ("Stopped {0} (pid {1}{2})" -f $label, $processId, $extra) -ForegroundColor Yellow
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
# A port can have MORE THAN ONE listener here. uvicorn binds with SO_REUSEADDR
# and no SO_EXCLUSIVEADDRUSE, so on Windows a fresh start binds successfully even
# while an orphaned worker still holds the same port — and the kernel then splits
# incoming connections between them, so a zombie silently swallows a share of the
# traffic and never answers it (connection timeouts that a restart won't clear).
# Kill every listener, then verify the port is actually clear.
foreach ($port in $Ports) {
    foreach ($c in @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
        if ($ProtectedPids -contains [int]$c.OwningProcess) {
            Write-Host ("Port {0} is held by system pid {1} - leaving it alone" -f `
                $port, $c.OwningProcess) -ForegroundColor Red
            continue
        }
        Stop-Tree $c.OwningProcess ("port {0} listener" -f $port)
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
    }
    $still = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
    if ($still) {
        Write-Host ("WARNING: port {0} still listening (pid {1}) - check for an orphan" -f `
            $port, (($still | Select-Object -ExpandProperty OwningProcess) -join ', ')) -ForegroundColor Red
    } else {
        Write-Host ("Port {0} clear" -f $port) -ForegroundColor DarkGray
    }
}

Write-Host 'All Smart-Truck services stopped.' -ForegroundColor Green
