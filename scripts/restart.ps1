<#
.SYNOPSIS
    Stops running Zero-DTE services via stop.bat and starts them fresh via start.bat.

.EXAMPLE
    .\scripts\restart.ps1
    .\scripts\restart.ps1 -NoBrowser
    .\scripts\restart.ps1 -BackendPort 8010 -FrontendPort 3005
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$StartArgs
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $ScriptDir "stop.bat")
Start-Sleep -Seconds 1
& (Join-Path $ScriptDir "start.bat") @StartArgs
