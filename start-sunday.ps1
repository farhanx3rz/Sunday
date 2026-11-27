<#
.SYNOPSIS
    Single-command launcher for the complete Sunday ecosystem.
.DESCRIPTION
    1. Verifies/starts PostgreSQL container (sunday-postgres-15432).
    2. Verifies/starts Ollama local inference service.
    3. Starts Sunday FastAPI Backend on http://127.0.0.1:8000 (or 0.0.0.0 with -AllowLan).
    4. Starts Sunday PC Worker (sunday-pc-worker.exe).
    5. Starts Desktop UI / Vite on http://127.0.0.1:5173 and opens browser.
    6. Automatically cleans up all background processes on Ctrl+C or window close.
#>
param(
    [switch]$AllowLan
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Starting Sunday Environment...        " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

# 1. Database Check (Docker PostgreSQL or Fallback)
Write-Host "[1/5] Checking Database..." -ForegroundColor Yellow
$databaseUrl = "postgresql+asyncpg://sunday:sunday@127.0.0.1:15432/sunday"
$dockerRunning = $false
try {
    $dockerInfo = docker info 2>&1
    if ($LASTEXITCODE -eq 0) {
        $dockerRunning = $true
    }
} catch {
    $dockerRunning = $false
}

if ($dockerRunning) {
    $pgContainer = docker ps -q --filter "name=sunday-postgres-15432"
    if (-not $pgContainer) {
        Write-Host "      Starting sunday-postgres-15432 container..." -ForegroundColor Gray
        docker start sunday-postgres-15432 2>$null | Out-Null
    }
    Write-Host "      PostgreSQL is ready on port 15432." -ForegroundColor Green
} else {
    Write-Host "      Docker Desktop not running. Falling back to local SQLite database (sunday.db)..." -ForegroundColor DarkCyan
    $databaseUrl = "sqlite+aiosqlite:///$($RepoRoot.Replace('\', '/'))/sunday.db"
}

# 2. Local Model Inference Services (Ollama & SenseNova)
Write-Host "[2/5] Checking local model inference services..." -ForegroundColor Yellow
$ollamaUp = Test-NetConnection -ComputerName 127.0.0.1 -Port 11434 -WarningAction SilentlyContinue
if (-not $ollamaUp.TcpTestSucceeded) {
    Write-Host "      Attempting to start Ollama in background..." -ForegroundColor Gray
    try {
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    } catch {
        Write-Host "      Notice: Ollama could not be auto-started; continuing with cloud/offline models." -ForegroundColor DarkYellow
    }
}
$ollamaCheck = Test-NetConnection -ComputerName 127.0.0.1 -Port 11434 -WarningAction SilentlyContinue
if ($ollamaCheck.TcpTestSucceeded) {
    Write-Host "      Ollama local runner is ready on port 11434." -ForegroundColor Green
} else {
    Write-Host "      Ollama not listening on port 11434 (offline)." -ForegroundColor DarkYellow
}

# SenseNova Vulkan Service Check & Start
$senseNovaPath = "C:\AI\SenseNova"
$senseNovaStartedByLauncher = $false
if (Test-Path "$senseNovaPath\start-sensenova.ps1") {
    $senseNovaCheck = Test-NetConnection -ComputerName 127.0.0.1 -Port 8008 -WarningAction SilentlyContinue
    if (-not $senseNovaCheck.TcpTestSucceeded) {
        Write-Host "      Starting SenseNova Vulkan engine on port 8008..." -ForegroundColor Gray
        try {
            $null = & "$senseNovaPath\start-sensenova.ps1"
            $retries = 45
            while ($retries -gt 0) {
                try {
                    $res = Invoke-RestMethod -Uri "http://127.0.0.1:8008/health" -Method Get -TimeoutSec 2
                    if ($res.status -eq "ok") {
                        $senseNovaStartedByLauncher = $true
                        break
                    }
                } catch {
                    Start-Sleep -Milliseconds 1000
                    $retries--
                }
            }
        } catch {
            Write-Host "      Notice: SenseNova could not be started: $_" -ForegroundColor DarkYellow
        }
    }
    $senseNovaReady = $false
    try {
        $snHealth = Invoke-RestMethod -Uri "http://127.0.0.1:8008/health" -Method Get -TimeoutSec 2
        if ($snHealth.status -eq "ok") {
            $senseNovaReady = $true
        }
    } catch {
        $senseNovaReady = $false
    }
    if ($senseNovaReady) {
        Write-Host "      SenseNova-Loop GPU engine is ready on port 8008." -ForegroundColor Green
        $env:SUNDAY_SENSENOVA_BASE_URL = "http://127.0.0.1:8008/v1"
        $env:SUNDAY_SENSENOVA_ENABLED = "1"
    } else {
        Write-Host "      SenseNova not ready on port 8008." -ForegroundColor DarkYellow
        $env:SUNDAY_SENSENOVA_ENABLED = "0"
    }
}

# Gemini Web2API Proxy Check & Start
$geminiWeb2ApiDir = Join-Path $RepoRoot "third_party\gemini-web2api"
$geminiWeb2ApiExe = Join-Path $geminiWeb2ApiDir "gemini-web2api.exe"
$geminiWeb2ApiConfig = Join-Path $geminiWeb2ApiDir "config.json"
$geminiWeb2ApiProcess = $null
if ((Test-Path $geminiWeb2ApiExe) -and (Test-Path $geminiWeb2ApiConfig)) {
    $geminiCheck = Test-NetConnection -ComputerName 127.0.0.1 -Port 8081 -WarningAction SilentlyContinue
    if (-not $geminiCheck.TcpTestSucceeded) {
        Write-Host "      Starting Gemini Web2API proxy on port 8081..." -ForegroundColor Gray
        $geminiWeb2ApiProcess = Start-Process -FilePath $geminiWeb2ApiExe -ArgumentList "--config", $geminiWeb2ApiConfig -WorkingDirectory $geminiWeb2ApiDir -WindowStyle Hidden -PassThru
        Start-Sleep -Milliseconds 800
    }
    $geminiReadyCheck = Test-NetConnection -ComputerName 127.0.0.1 -Port 8081 -WarningAction SilentlyContinue
    if ($geminiReadyCheck.TcpTestSucceeded) {
        Write-Host "      Gemini Web2API proxy is ready on port 8081." -ForegroundColor Green
    } else {
        Write-Host "      Notice: Gemini Web2API proxy did not bind port 8081 yet." -ForegroundColor DarkYellow
    }
}

# Stop any orphaned Sunday PC Worker or port 8000 / 5173 listeners from previous runs
Get-Process -Name "sunday-pc-worker" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
foreach ($cleanupPort in @(8000, 5173)) {
    Get-NetTCPConnection -LocalPort $cleanupPort -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.OwningProcess -gt 0) {
            & taskkill /F /T /PID $_.OwningProcess 2>$null | Out-Null
        }
    }
}

# 3. Start Sunday Backend API
Write-Host "[3/5] Starting Sunday Backend API..." -ForegroundColor Yellow
$env:PYTHONPATH = "$RepoRoot\backend"
$env:SUNDAY_DATABASE_URL = $databaseUrl
$env:SUNDAY_TASK_STORE = "sql"
$env:SUNDAY_SECURITY_STATE_FILE = "$RepoRoot\sunday_security_state.json"
$env:SUNDAY_ROUTING_STATE_FILE = "$RepoRoot\sunday_routing_state.json"
$env:SUNDAY_RESTRICTED_ROOTS = "$RepoRoot"
if (-not $env:SUNDAY_SECRET_KEY) {
    $sundayHome = Join-Path $env:USERPROFILE ".sunday"
    $secretFile = Join-Path $sundayHome "secret_key"
    if (Test-Path $secretFile) {
        $env:SUNDAY_SECRET_KEY = (Get-Content $secretFile -Raw).Trim()
    } else {
        New-Item -ItemType Directory -Force $sundayHome | Out-Null
        $bytes = New-Object byte[] 32
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $env:SUNDAY_SECRET_KEY = -join ($bytes | ForEach-Object { $_.ToString("x2") })
        Set-Content -Path $secretFile -Value $env:SUNDAY_SECRET_KEY -NoNewline -Encoding UTF8
        Write-Host "      Generated random first-run SUNDAY_SECRET_KEY in $secretFile" -ForegroundColor Gray
    }
}
$apiHost = if ($AllowLan) { "0.0.0.0" } else { "127.0.0.1" }
$workerExe = "$RepoRoot\apps\pc-worker\dist\sunday-pc-worker.exe"
if (Test-Path $workerExe) {
    $env:SUNDAY_WORKER_EXECUTABLE = $workerExe
}

$backendProcess = Start-Process -FilePath "python" `
    -ArgumentList "-m", "uvicorn", "sunday.api.app:app", "--host", $apiHost, "--port", "8000", "--reload", "--reload-dir", "$RepoRoot\backend" `
    -WorkingDirectory $RepoRoot `
    -PassThru

# Wait for backend health check (up to 20s)
$retries = 40
$backendReady = $false
while ($retries -gt 0) {
    if ($backendProcess.HasExited) {
        Write-Host "      ERROR: Backend process exited early with code $($backendProcess.ExitCode)." -ForegroundColor Red
        break
    }
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -Method Get -TimeoutSec 1
        if ($resp.status -eq "ok" -or $resp.healthy -or $resp.status -eq "healthy") {
            $backendReady = $true
            break
        }
    } catch {
        Start-Sleep -Milliseconds 500
        $retries--
    }
}
if ($backendReady) {
    Write-Host "      Backend healthy on http://127.0.0.1:8000." -ForegroundColor Green
} elseif (-not $backendProcess.HasExited) {
    Write-Host "      Backend still starting on http://127.0.0.1:8000." -ForegroundColor DarkYellow
}

# 4. Start Sunday PC Worker (with auto-enrollment & pairing)
Write-Host "[4/5] Preparing Sunday PC Worker..." -ForegroundColor Yellow
$workerProcess = $null

Write-Host "      Checking PC Worker device pairing..." -ForegroundColor Gray
$env:PYTHONPATH = "$RepoRoot\backend;$RepoRoot\apps\pc-worker"
$env:SUNDAY_DATABASE_URL = $databaseUrl
$pairingRaw = (python -m sunday.devices.pairing_helper --json)
$deviceId = $null
$credentialEpoch = "1"
if ($pairingRaw) {
    try {
        $pairingObj = $pairingRaw | ConvertFrom-Json
        if ($pairingObj.device_id) {
            $deviceId = "$($pairingObj.device_id)".Trim()
        }
        if ($pairingObj.credential_epoch) {
            $credentialEpoch = "$($pairingObj.credential_epoch)".Trim()
        }
    } catch {
        $deviceId = "$pairingRaw".Trim()
    }
}

if ($deviceId) {
    Write-Host "      Worker paired (Device ID: $deviceId, Epoch: $credentialEpoch)." -ForegroundColor Green
    $env:SUNDAY_WORKER_CLOUD_URL = "ws://127.0.0.1:8000/devices/connect"
    $env:SUNDAY_WORKER_DEVICE_ID = $deviceId
    $env:SUNDAY_WORKER_CREDENTIAL_EPOCH = $credentialEpoch
    $userProfileRoot = [System.Environment]::GetFolderPath('UserProfile')
    $mountedDrives = Get-PSDrive -PSProvider FileSystem | ForEach-Object { $_.Root }
    $allWorkerRoots = @($RepoRoot, $userProfileRoot) + $mountedDrives | Where-Object { $_ } | Select-Object -Unique
    $env:SUNDAY_WORKER_APPROVED_ROOTS = ($allWorkerRoots -join ';')
    $env:SUNDAY_OFFLINE_LOCK = "unlocked"
    if (-not $env:SUNDAY_BROWSER_HEADLESS) {
        $env:SUNDAY_BROWSER_HEADLESS = "0"
    }

    if (Test-Path $workerExe) {
        $workerProcess = Start-Process -FilePath $workerExe -WorkingDirectory "$RepoRoot\apps\pc-worker" -PassThru -WindowStyle Minimized
        Start-Sleep -Seconds 2
        if ($workerProcess.HasExited) {
            Write-Host "      Worker executable exited early (code $($workerProcess.ExitCode)); falling back to Python worker..." -ForegroundColor DarkYellow
            $workerProcess = $null
        } else {
            Write-Host "      PC Worker running (PID: $($workerProcess.Id))." -ForegroundColor Green
        }
    }

    if (-not $workerProcess) {
        $workerProcess = Start-Process -FilePath "python" -ArgumentList "-m", "sunday_worker.main" -WorkingDirectory "$RepoRoot\apps\pc-worker" -PassThru -WindowStyle Minimized
        Start-Sleep -Seconds 1
        if (-not $workerProcess.HasExited) {
            Write-Host "      PC Worker running via Python module (PID: $($workerProcess.Id))." -ForegroundColor Green
        } else {
            Write-Host "      Warning: Python PC Worker fallback exited early (code $($workerProcess.ExitCode))." -ForegroundColor Red
        }
    }
} else {
    Write-Host "      Warning: Could not auto-pair device. PC Worker automation will remain unavailable." -ForegroundColor DarkYellow
}

# 5. Start Frontend Dev Server
Write-Host "[5/5] Starting Frontend Dashboard..." -ForegroundColor Yellow
$frontendProcess = Start-Process -FilePath "npm.cmd" `
    -ArgumentList "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173", "--strictPort" `
    -WorkingDirectory "$RepoRoot\apps\desktop" `
    -PassThru

$frontendReady = $false
$feRetries = 30
while ($feRetries -gt 0) {
    if ($frontendProcess.HasExited) {
        Write-Host "      Warning: Frontend dev server exited early (code $($frontendProcess.ExitCode))." -ForegroundColor Red
        break
    }
    $feCheck = Test-NetConnection -ComputerName 127.0.0.1 -Port 5173 -WarningAction SilentlyContinue
    if ($feCheck.TcpTestSucceeded) {
        $frontendReady = $true
        break
    }
    Start-Sleep -Milliseconds 500
    $feRetries--
}
if ($frontendReady) {
    Write-Host "      Frontend ready on http://127.0.0.1:5173." -ForegroundColor Green
    Start-Process "http://127.0.0.1:5173"
} else {
    Write-Host "      Frontend starting on http://127.0.0.1:5173." -ForegroundColor DarkYellow
}

Write-Host "`n=======================================================" -ForegroundColor Cyan
Write-Host "  Sunday is running!" -ForegroundColor Green
Write-Host "  - Frontend:  http://127.0.0.1:5173" -ForegroundColor White
Write-Host "  - Backend:   http://127.0.0.1:8000" -ForegroundColor White
Write-Host "  - API Docs:  http://127.0.0.1:8000/docs" -ForegroundColor White
Write-Host "  Press [CTRL+C] in this window to stop all services." -ForegroundColor Cyan
Write-Host "=======================================================`n" -ForegroundColor Cyan

# Keep launcher alive and trap exit to shut down child processes
try {
    while ($true) {
        if ($backendProcess.HasExited) {
            Write-Host "Backend process terminated." -ForegroundColor Red
            break
        }
        Start-Sleep -Seconds 1
    }
} finally {
    Write-Host "`nStopping Sunday services..." -ForegroundColor Yellow
    if ($backendProcess -and -not $backendProcess.HasExited) {
        & taskkill /F /T /PID $backendProcess.Id 2>$null | Out-Null
    }
    if ($workerProcess -and -not $workerProcess.HasExited) {
        & taskkill /F /T /PID $workerProcess.Id 2>$null | Out-Null
    }
    Get-Process -Name "sunday-pc-worker" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    if ($frontendProcess -and -not $frontendProcess.HasExited) {
        & taskkill /F /T /PID $frontendProcess.Id 2>$null | Out-Null
    }
    if ($senseNovaStartedByLauncher -and (Test-Path "$senseNovaPath\stop-sensenova.ps1")) {
        Write-Host "Stopping SenseNova server..." -ForegroundColor Gray
        & "$senseNovaPath\stop-sensenova.ps1"
    }
    if ($geminiWeb2ApiProcess -and -not $geminiWeb2ApiProcess.HasExited) {
        & taskkill /F /T /PID $geminiWeb2ApiProcess.Id 2>$null | Out-Null
    }
    Write-Host "All Sunday services stopped." -ForegroundColor Green
}
