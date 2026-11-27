$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$WorkerExe = Join-Path $RepoRoot "apps\pc-worker\dist\sunday-pc-worker.exe"
$env:SUNDAY_WORKER_EXECUTABLE = $WorkerExe

$IsAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $IsAdmin) {
    Write-Warning "Session is NOT elevated. Running AppContainer + non-elevated check; elevate PowerShell to verify Windows Defender Firewall ENFORCED rules."
}

python (Join-Path $PSScriptRoot "verify_offline_lock_elevated.py")
exit $LASTEXITCODE
