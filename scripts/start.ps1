<#
.SYNOPSIS
    Starts both the FastAPI backend and Next.js frontend for the SPX/SPY 0DTE & 1DTE Quant Options Engine.

.EXAMPLE
    .\scripts\start.ps1
    .\scripts\start.ps1 -BackendPort 8010 -FrontendPort 3005
    .\scripts\start.ps1 -Prod -NoBrowser
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 3000,
    [string]$BackendHost = "",
    [switch]$LanAccess,
    [switch]$Prod,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"

function Test-PortAvailable {
    param([int]$Port)
    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($null -ne $listeners) {
        return $false
    }
    try {
        $tcp = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
        $tcp.Start()
        $tcp.Stop()
        return $true
    } catch {
        return $false
    }
}

function Find-AvailablePort {
    param(
        [int]$StartPort,
        [int[]]$Exclude = @()
    )
    $port = $StartPort
    for ($i = 0; $i -lt 100; $i++) {
        if (($Exclude -notcontains $port) -and (Test-PortAvailable -Port $port)) {
            return $port
        }
        $port++
    }
    throw "Could not find an available port starting at $StartPort."
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor DarkCyan
Write-Host "  SPX/SPY 0DTE & 1DTE Quant Options Engine - Local Startup  " -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor DarkCyan
Write-Host ""

# 1. Auto-select next available ports if requested defaults are occupied
$RequestedBackendPort = $BackendPort
$BackendPort = Find-AvailablePort -StartPort $BackendPort
if ($BackendPort -ne $RequestedBackendPort) {
    Write-Host "[INFO] Port $RequestedBackendPort is in use -> auto-selected backend port $BackendPort." -ForegroundColor Yellow
}

$RequestedFrontendPort = $FrontendPort
$FrontendPort = Find-AvailablePort -StartPort $FrontendPort -Exclude @($BackendPort)
if ($FrontendPort -ne $RequestedFrontendPort) {
    Write-Host "[INFO] Port $RequestedFrontendPort is in use -> auto-selected frontend port $FrontendPort." -ForegroundColor Yellow
}

# 2. Ensure backend/.env exists
$EnvFile = Join-Path $BackendDir ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Write-Host "[SETUP] Creating backend\.env from .env.example (MOCK_MODE=true)..." -ForegroundColor Yellow
    Copy-Item $EnvExample $EnvFile
}

# 3. Ensure Python venv is synced
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[SETUP] Syncing Python 3.12 backend environment via uv..." -ForegroundColor Yellow
    & uv sync --directory $BackendDir --python 3.12
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# 4. Ensure Frontend node_modules exist
$NodeModules = Join-Path $FrontendDir "node_modules"
if (-not (Test-Path $NodeModules)) {
    Write-Host "[SETUP] Installing frontend npm dependencies..." -ForegroundColor Yellow
    & npm.cmd install --prefix $FrontendDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# 5. Wire dynamic CORS & frontend API/WS endpoints for the chosen ports
$EffectiveBackendHost = if ($BackendHost.Trim()) { $BackendHost.Trim() } elseif ($LanAccess) { "0.0.0.0" } else { "127.0.0.1" }
$env:API_HOST = $EffectiveBackendHost
$env:CORS_ORIGINS = "http://localhost:$FrontendPort,http://127.0.0.1:$FrontendPort"
$env:BACKEND_INTERNAL_URL = "http://127.0.0.1:$BackendPort"
$env:NEXT_PUBLIC_API_URL = "/api/backend"
$env:NEXT_PUBLIC_WS_URL = "ws://127.0.0.1:$BackendPort/ws/market-state"

# Forward API_AUTH_KEY from backend/.env into the Next.js server-side proxy process (never exposed to browser)
if (-not $env:API_AUTH_KEY -and (Test-Path $EnvFile)) {
    $authLine = Get-Content $EnvFile | Where-Object { $_ -match '^\s*API_AUTH_KEY\s*=' } | Select-Object -First 1
    if ($authLine) {
        $val = ($authLine -split '=', 2)[1].Trim().Trim('"').Trim("'")
        if ($val) { $env:API_AUTH_KEY = $val }
    }
}

# 6. Clean rebuild when running in -Prod mode so NEXT_PUBLIC_* URLs are baked in cleanly
if ($Prod) {
    $NextCacheDir = Join-Path $FrontendDir ".next"
    if (Test-Path $NextCacheDir) {
        Remove-Item -Recurse -Force $NextCacheDir
    }
    Write-Host "[BUILD] Building Next.js production bundle for backend port $BackendPort..." -ForegroundColor Yellow
    & npm.cmd run build --prefix $FrontendDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$BackendProc = $null
$FrontendProc = $null
$PidFile = Join-Path $RepoRoot ".running-pids.json"

function Save-RuntimePids {
    $payload = [ordered]@{
        started_at    = (Get-Date).ToUniversalTime().ToString("o")
        launcher_pid  = $PID
        backend_pid   = if ($BackendProc) { $BackendProc.Id } else { $null }
        backend_port  = $BackendPort
        frontend_pid  = if ($FrontendProc) { $FrontendProc.Id } else { $null }
        frontend_port = $FrontendPort
    }
    $payload | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8
}

try {
    Write-Host "[BACKEND]  Starting FastAPI on http://${EffectiveBackendHost}:$BackendPort ..." -ForegroundColor Green
    $VenvUvicorn = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
    if (Test-Path $VenvUvicorn) {
        $BackendProc = Start-Process -FilePath $VenvUvicorn `
            -WorkingDirectory $BackendDir `
            -ArgumentList "app.main:app", "--host", $EffectiveBackendHost, "--port", "$BackendPort" `
            -PassThru -NoNewWindow
    } else {
        $BackendProc = Start-Process -FilePath "uv" `
            -ArgumentList "run", "--directory", $BackendDir, "uvicorn", "app.main:app", "--host", $EffectiveBackendHost, "--port", "$BackendPort" `
            -PassThru -NoNewWindow
    }
    Save-RuntimePids

    # Wait up to 20s for backend health endpoint
    $HealthUrl = "http://127.0.0.1:$BackendPort/api/health"
    $BackendReady = $false
    for ($i = 0; $i -lt 40; $i++) {
        if ($BackendProc.HasExited) {
            throw "Backend process exited unexpectedly with code $($BackendProc.ExitCode)."
        }
        try {
            $resp = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 2 -ErrorAction Stop
            if ($resp.status -eq "ok") {
                $BackendReady = $true
                $ModeLabel = if ($resp.mock_mode) { "MOCK_MODE" } else { "LIVE THETADATA" }
                Write-Host "[BACKEND]  Ready ($ModeLabel) -> $HealthUrl" -ForegroundColor Green
                break
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $BackendReady) {
        Write-Host "[WARN] Backend did not report ready within 20s; continuing to start frontend..." -ForegroundColor Yellow
    }

    $NextScript = if ($Prod) { "start" } else { "dev" }
    Write-Host "[FRONTEND] Starting Next.js ($NextScript) on http://localhost:$FrontendPort ..." -ForegroundColor Cyan
    $FrontendProc = Start-Process -FilePath "npm.cmd" `
        -ArgumentList "run", $NextScript, "--prefix", $FrontendDir, "--", "-p", "$FrontendPort" `
        -PassThru -NoNewWindow
    Save-RuntimePids

    Start-Sleep -Seconds 3

    $AppUrl = "http://localhost:$FrontendPort"
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor DarkGreen
    Write-Host "  Dashboard : $AppUrl" -ForegroundColor White
    Write-Host "  API Docs  : http://127.0.0.1:$BackendPort/docs" -ForegroundColor White
    Write-Host "  WS Stream : ws://127.0.0.1:$BackendPort/ws/market-state" -ForegroundColor White
    Write-Host "  Press Ctrl+C to stop both services cleanly." -ForegroundColor Yellow
    Write-Host "============================================================" -ForegroundColor DarkGreen
    Write-Host ""

    if (-not $NoBrowser) {
        Start-Process $AppUrl | Out-Null
    }

    # Monitor both processes until user presses Ctrl+C or either exits
    while (-not $BackendProc.HasExited -and -not $FrontendProc.HasExited) {
        Start-Sleep -Milliseconds 500
    }

    if ($BackendProc.HasExited) {
        Write-Host "[EXIT] Backend process stopped (exit code $($BackendProc.ExitCode))." -ForegroundColor Yellow
    }
    if ($FrontendProc.HasExited) {
        Write-Host "[EXIT] Frontend process stopped (exit code $($FrontendProc.ExitCode))." -ForegroundColor Yellow
    }
}
finally {
    Write-Host ""
    Write-Host "[STOP] Shutting down backend and frontend services..." -ForegroundColor Yellow
    if ($FrontendProc -and -not $FrontendProc.HasExited) {
        & taskkill /PID $FrontendProc.Id /T /F 2>$null | Out-Null
    }
    if ($BackendProc -and -not $BackendProc.HasExited) {
        & taskkill /PID $BackendProc.Id /T /F 2>$null | Out-Null
    }
    if (Test-Path $PidFile) {
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
    Write-Host "[STOP] All services stopped cleanly." -ForegroundColor Green
}
