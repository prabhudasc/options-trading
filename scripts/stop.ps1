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

function Get-AncestorPids {
    param([int]$StartPid)
    $set = [System.Collections.Generic.HashSet[int]]::new()
    $cur = $StartPid
    $depth = 0
    while ($cur -gt 0 -and $depth -lt 32 -and $set.Add($cur)) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId = $cur" -ErrorAction SilentlyContinue
        if ($null -eq $p -or -not $p.ParentProcessId) { break }
        $cur = [int]$p.ParentProcessId
        $depth++
    }
    return $set
}

$ExcludedPids = Get-AncestorPids -StartPid $PID
$NormalizedRoot = $RepoRoot.ToLowerInvariant()

function Test-IsProjectProcess {
    param(
        [int]$TargetPid,
        [string]$ExpectedKind,
        [Nullable[datetime]]$ExpectedStartedUtc
    )
    if ($TargetPid -le 0 -or $ExcludedPids.Contains($TargetPid)) { return $false }
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $TargetPid" -ErrorAction SilentlyContinue
    if ($null -eq $cim) { return $false }

    # Reject reused PIDs created well after .running-pids.json was written (>120s drift)
    if ($ExpectedStartedUtc -and $cim.CreationDate) {
        $createdUtc = $cim.CreationDate.ToUniversalTime()
        if ([Math]::Abs(($createdUtc - $ExpectedStartedUtc.Value).TotalSeconds) -gt 120) {
            return $false
        }
    }

    $cmd = if ($cim.CommandLine) { $cim.CommandLine } else { "" }
    $exe = if ($cim.ExecutablePath) { $cim.ExecutablePath } else { "" }
    $inRepo = $cmd.ToLowerInvariant().Contains($NormalizedRoot) -or $exe.ToLowerInvariant().Contains($NormalizedRoot)
    if (-not $inRepo) { return $false }

    switch ($ExpectedKind) {
        "backend"  { return ($cmd -match '(?i)uvicorn(\.exe)?["'']?\s+app\.main:app') -or ($cmd -match '(?i)python(\.exe)?["'']?.*app\.main:app') }
        "frontend" { return ($cmd -match '(?i)next(\.js|\s+dev|\s+start|\\dist\\bin\\next)') -or ($cmd -match '(?i)npm(\.cmd)?["'']?\s+run\s+(dev|start)') }
        "launcher" { return ($cmd -match '(?i)-File\s+.*[/\\]start\.ps1(["'']|\s|$)') }
        default    { return $true }
    }
}

function Stop-ProcessTree {
    param(
        [int]$TargetPid,
        [string]$Label
    )
    if ($TargetPid -le 0 -or $ExcludedPids.Contains($TargetPid)) { return $false }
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
        [Nullable[datetime]]$startedUtc = $null
        if ($info.started_at) {
            try { $startedUtc = [datetime]::Parse($info.started_at).ToUniversalTime() } catch {}
        }
        if ($info.frontend_pid -and (Test-IsProjectProcess -TargetPid ([int]$info.frontend_pid) -ExpectedKind "frontend" -ExpectedStartedUtc $startedUtc)) {
            if (Stop-ProcessTree -TargetPid ([int]$info.frontend_pid) -Label "Frontend (port $($info.frontend_port))") {
                $StoppedAny = $true
            }
        }
        if ($info.backend_pid -and (Test-IsProjectProcess -TargetPid ([int]$info.backend_pid) -ExpectedKind "backend" -ExpectedStartedUtc $startedUtc)) {
            if (Stop-ProcessTree -TargetPid ([int]$info.backend_pid) -Label "Backend (port $($info.backend_port))") {
                $StoppedAny = $true
            }
        }
        if ($info.launcher_pid -and (Test-IsProjectProcess -TargetPid ([int]$info.launcher_pid) -ExpectedKind "launcher" -ExpectedStartedUtc $startedUtc)) {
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
$Candidates = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    -not $ExcludedPids.Contains([int]$_.ProcessId) -and
    $_.CommandLine -and
    (
        $_.CommandLine.ToLowerInvariant().Contains($NormalizedRoot) -or
        ($_.ExecutablePath -and $_.ExecutablePath.ToLowerInvariant().Contains($NormalizedRoot))
    ) -and
    (
        $_.CommandLine -match '(?i)uvicorn(\.exe)?["'']?\s+app\.main:app' -or
        $_.CommandLine -match '(?i)next(\.js|\s+dev|\s+start|\\dist\\bin\\next)' -or
        $_.CommandLine -match '(?i)-File\s+.*[/\\]start\.ps1(["'']|\s|$)'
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
