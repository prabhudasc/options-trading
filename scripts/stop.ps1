<#
.SYNOPSIS
    Cleanly stops the Zero-DTE Options Engine backend and frontend services started in this workspace.
    Only terminates processes owned by this project (never touches unrelated apps on other ports).

.EXAMPLE
    .\scripts\stop.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "SilentlyContinue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$PidFile = Join-Path $RepoRoot ".running-pids.json"
$StoppedAny = $false

function Stop-ProcessTree {
    param(
        [int]$TargetPid,
        [string]$Label
    )
    if ($TargetPid -le 0 -or $TargetPid -eq $PID) { return $false }
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if ($null -eq $proc) { return $false }

    & taskkill /PID $TargetPid /T /F 2>$null | Out-Null
    Write-Host "[STOP] Stopped $Label (PID $TargetPid)" -ForegroundColor Green
    return $true
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor DarkYellow
Write-Host "  SPX/SPY 0DTE & 1DTE Quant Options Engine - Stop Services  " -ForegroundColor Yellow
Write-Host "============================================================" -ForegroundColor DarkYellow
Write-Host ""

# 1. Stop exact processes tracked in .running-pids.json (written by start.ps1)
if (Test-Path $PidFile) {
    try {
        $info = Get-Content $PidFile -Raw | ConvertFrom-Json
        if ($info.frontend_pid) {
            if (Stop-ProcessTree -TargetPid ([int]$info.frontend_pid) -Label "Frontend (port $($info.frontend_port))") {
                $StoppedAny = $true
            }
        }
        if ($info.backend_pid) {
            if (Stop-ProcessTree -TargetPid ([int]$info.backend_pid) -Label "Backend (port $($info.backend_port))") {
                $StoppedAny = $true
            }
        }
        if ($info.launcher_pid) {
            if (Stop-ProcessTree -TargetPid ([int]$info.launcher_pid) -Label "Startup launcher") {
                $StoppedAny = $true
            }
        }
    } catch {
        Write-Host "[WARN] Could not parse .running-pids.json; falling back to workspace scan." -ForegroundColor Yellow
    } finally {
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
}

# 2. Safe fallback: find any lingering backend/frontend processes scoped strictly to this repo path
$NormalizedRoot = $RepoRoot.ToLowerInvariant()
$SelfProc = Get-CimInstance Win32_Process -Filter "ProcessId = $PID" -ErrorAction SilentlyContinue
$ParentPid = if ($SelfProc) { [int]$SelfProc.ParentProcessId } else { -1 }

$Candidates = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ProcessId -ne $PID -and
    $_.ProcessId -ne $ParentPid -and
    $_.CommandLine -and
    (
        $_.CommandLine.ToLowerInvariant().Contains($NormalizedRoot) -or
        ($_.ExecutablePath -and $_.ExecutablePath.ToLowerInvariant().Contains($NormalizedRoot))
    ) -and
    (
        $_.CommandLine -match "uvicorn(\.exe)?\s+app\.main:app" -or
        $_.CommandLine -match "next(\.js|\s+dev|\s+start|\\dist\\bin\\next)" -or
        $_.CommandLine -match "-File\s+.*start\.ps1"
    )
}

foreach ($c in $Candidates) {
    if (Stop-ProcessTree -TargetPid ([int]$c.ProcessId) -Label "$($c.Name)") {
        $StoppedAny = $true
    }
}

if (-not $StoppedAny) {
    Write-Host "[INFO] No running Zero-DTE backend or frontend processes were found." -ForegroundColor Cyan
} else {
    Write-Host ""
    Write-Host "[DONE] All Zero-DTE Options Engine services have been stopped." -ForegroundColor Green
}
Write-Host ""
