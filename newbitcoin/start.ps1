<#
.SYNOPSIS
    Starts the Q-Coin local development environment, including the Backend API, Frontend Server, and Cloudflare Tunnel.
    This script will automatically request Administrator privileges if not already elevated.
.DESCRIPTION
    This script performs the following actions:
    1.  Checks for Administrator privileges and re-launches itself if necessary.
    2.  Stops any lingering Python or Cloudflared processes from previous sessions.
    3.  Sets up a Python virtual environment (.venv) and installs dependencies from requirements.txt.
    4.  Starts the Backend API (main.py) as a background job.
    5.  Starts the Frontend server (http.server) as a background job.
    6.  Verifies that the background jobs started successfully.
    7.  Starts the Cloudflare Tunnel in the foreground, displaying its logs.
    8.  Sets up a trap to gracefully shut down all services when you press CTRL+C.
#>

# --- Administrator Check ---
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Warning "This script requires Administrator privileges to manage services and ports. Requesting elevation..."
    Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

# --- Script Configuration ---
$ProjectDir = $PSScriptRoot
$VenvDir = Join-Path $ProjectDir ".venv"
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$FePort = 5173
$ApiPort = 5000
$CloudflareToken = "eyJhIjoiNWIzNzZkYmMyZmIwNmQwMDE1NjQ5MTNhYWFhZjY3NzYiLCJzIjoiMDRha09UVDJJSWtldk1wcEkwazRkMU5nUVlJQ2tLMittQlBxN1VUNUFBYz0iLCJ0IjoiNWUzMzdjYzktYWY0NC00ZmRhLTkwYzMtZDAxNTA2ZWY1Y2Y5In0="

# --- Graceful Shutdown Handler ---
trap {
    Write-Host "`n[QCOIN] Shutting down all services..." -ForegroundColor Cyan
    Get-Job | Stop-Job -ErrorAction SilentlyContinue
    Get-Job | Remove-Job -ErrorAction SilentlyContinue
    Stop-Process -Name "cloudflared" -Force -ErrorAction SilentlyContinue
    Write-Host "[QCOIN] All services stopped." -ForegroundColor Green
    break
}

# --- Main Execution ---
Set-Location $ProjectDir
Write-Host "[QCOIN] Using project directory: $ProjectDir"

# 1. Stop Previous Services
Write-Host "[QCOIN] Stopping any running services..." -ForegroundColor Cyan
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like "*$ProjectDir*" } | ForEach-Object {
    Write-Host "Stopping stale Python process with PID: $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Stop-Process -Name "cloudflared" -Force -ErrorAction SilentlyContinue

# 2. Environment Setup (Nuke and Pave)
Write-Host "[QCOIN] Forcefully recreating Python virtual environment to ensure a clean state..." -ForegroundColor Yellow
if (Test-Path $VenvDir) {
    Remove-Item -Recurse -Force $VenvDir -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1 # Give a moment for file handles to be released
}

py -3 -m venv $VenvDir
if ($LASTEXITCODE -ne 0) {
    Write-Host "[QCOIN] FATAL: Failed to create virtual environment." -ForegroundColor Red
    pause; exit 1
}

# Explicitly use ensurepip to guarantee pip exists and is up-to-date.
Write-Host "[QCOIN] Ensuring pip is installed..."
& $PythonExe -m ensurepip --upgrade
if ($LASTEXITCODE -ne 0) {
    Write-Host "[QCOIN] FATAL: Failed to install pip into the virtual environment." -ForegroundColor Red
    pause; exit 1
}


# 3. Install Dependencies
Write-Host "[QCOIN] Installing Python dependencies..."
& $PythonExe -m pip install --upgrade --quiet pip
& $PythonExe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "[QCOIN] FATAL: Failed to install dependencies." -ForegroundColor Red
    pause; exit 1
}

# 4. Start Background Jobs
Write-Host "[QCOIN] Starting Backend API and Frontend servers..." -ForegroundColor Cyan
$apiJob = Start-Job -Name "QCoinAPI" -ScriptBlock {
    param($path, $py)
    Set-Location $path
    & $py main.py 2>&1
} -ArgumentList $ProjectDir, $PythonExe

$feJob = Start-Job -Name "QCoinFE" -ScriptBlock {
    param($path, $py, $port)
    Set-Location $path
    & $py -m http.server $port 2>&1
} -ArgumentList $ProjectDir, $PythonExe, $FePort

# 5. Verify Jobs
Write-Host "[QCOIN] Verifying services startup..."
Start-Sleep -Seconds 5
$jobs = @($apiJob, $feJob)
foreach ($job in $jobs) {
    if ($job.State -ne 'Running') {
        Write-Host "[QCOIN] FATAL: Job '$($job.Name)' failed to start or crashed." -ForegroundColor Red
        Receive-Job $job
        pause; exit 1
    }
}
Write-Host "[QCOIN] Backend and Frontend are running." -ForegroundColor Green

# 6. Start Cloudflare Tunnel
Write-Host "[QCOIN] Starting Cloudflare Tunnel. This window will show tunnel logs." -ForegroundColor Cyan
Write-Host "[QCOIN] Press CTRL+C to stop all services."
cloudflared tunnel run --token $CloudflareToken

# Keep script running to hold the trap
while ($true) { Start-Sleep -Seconds 60 }
