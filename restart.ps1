<#
.SYNOPSIS
    Stops running Zero-DTE services via stop.bat and starts them fresh via start.bat.

.EXAMPLE
    .\restart.ps1
    .\restart.ps1 -NoBrowser
    .\restart.ps1 -BackendPort 8010 -FrontendPort 3005
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$StartArgs
)

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $RepoRoot "stop.bat")
Start-Sleep -Seconds 1
& (Join-Path $RepoRoot "start.bat") @StartArgs
