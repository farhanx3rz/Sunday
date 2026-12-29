[CmdletBinding()]
param(
    [ValidateSet('x64')][string]$Architecture = 'x64'
)
$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path $PSScriptRoot -Parent
$TailRemoteRoot = Join-Path $RepoRoot 'third_party\tailremote'
$BuildDir = Join-Path $TailRemoteRoot 'build'
$BinDir = Join-Path $RepoRoot 'apps\pc-worker\sunday_worker\_bin'

if (!(Test-Path -LiteralPath $TailRemoteRoot)) {
    throw "Missing vendored TailRemote directory at $TailRemoteRoot"
}

Write-Host "Building minimal Mbed TLS 3.6.4 ($Architecture)..."
& (Join-Path $TailRemoteRoot 'tailrtc\scripts\build_mbedtls_min.ps1') -Architecture $Architecture | Out-Host

Write-Host "Configuring SundayStreamHost..."
& cmake -S (Join-Path $TailRemoteRoot 'windows') -B $BuildDir -G "Visual Studio 17 2022" -A $Architecture `
    -DTAILREMOTE_BUILD_TESTS=OFF `
    -DTAILREMOTE_HTTP_TESTS=OFF | Out-Host
if ($LASTEXITCODE -ne 0) { throw "CMake configure failed" }

Write-Host "Building SundayStreamHost (Release)..."
& cmake --build $BuildDir --config Release --target SundayStreamHost --parallel | Out-Host
if ($LASTEXITCODE -ne 0) { throw "SundayStreamHost build failed" }

$ExeSrc = Join-Path $BuildDir 'Release\sunday_stream_host.exe'
if (!(Test-Path -LiteralPath $ExeSrc)) {
    throw "Expected binary missing: $ExeSrc"
}

New-Item -ItemType Directory -Force $BinDir | Out-Null
$ExeDst = Join-Path $BinDir 'sunday_stream_host.exe'
Copy-Item -LiteralPath $ExeSrc -Destination $ExeDst -Force

$Info = Get-Item -LiteralPath $ExeDst
Write-Host "Built $ExeDst ($([Math]::Round($Info.Length / 1024, 1)) KB)"
