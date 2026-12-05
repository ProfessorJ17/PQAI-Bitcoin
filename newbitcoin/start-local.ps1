param()

# --- Script Configuration ---
$ProjectDir = $PSScriptRoot
$VenvDir = Join-Path $ProjectDir ".venv"
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$FePort = 5173
$ApiPort = 5000
# IMPORTANT: This is the token for your pre-configured Cloudflare Tunnel.
$CloudflareToken = "eyJhIjoiNWIzNzZkYmMyZmIwNmQwMDE1NjQ5MTNhYWFhZjY3NzYiLCJzIjoiMDRha09UVDJJSWtldk1wcEkwazRkMU5nUVlJQ2tLMittQlBxN1VUNUFBYz0iLCJ0IjoiNWUzMzdjYzktYWY0NC00ZmRhLTkwYzMtZDAxNTA2ZWY1Y2Y5In0="

# --- Function to check if a port is in use ---
function Test-Port {
    param($port)
    try {
        $listener = [System.Net.Sockets.TcpListener]$port
        $listener.Start()
        $listener.Stop()
        return $false # Port is free
    } catch {
        return $true # Port is in use
    }
}

# --- Stop Previous Services ---
Write-Host "[QCOIN] Stopping any running services..." -ForegroundColor Cyan
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like "*$ProjectDir*" } | ForEach-Object {
    Write-Host "Stopping stale Python process with PID: $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Stop-Process -Name "cloudflared" -Force -ErrorAction SilentlyContinue

# --- Environment Setup ---
# Forcefully remove the old virtual environment to ensure a clean slate
if (Test-Path $VenvDir) {
    Write-Host "[QCOIN] Removing potentially corrupted virtual environment..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $VenvDir
}

Set-Location $ProjectDir
Write-Host "[QCOIN] Project Directory: $ProjectDir"

# 1. Check for Firebase Admin SDK Key
$firebaseSdkPath = Join-Path $ProjectDir "firebase-adminsdk.json"
if (-not (Test-Path $firebaseSdkPath)) {
    Write-Host "[QCOIN] FATAL: firebase-adminsdk.json not found in the project root." -ForegroundColor Red
    exit 1
}

# 2. Create Python Virtual Environment
Write-Host "[QCOIN] Creating clean Python virtual environment at '$VenvDir'..."
py -3 -m venv $VenvDir --upgrade-deps
if ($LASTEXITCODE -ne 0) {
    Write-Host "[QCOIN] FATAL: Failed to create virtual environment." -ForegroundColor Red
    exit 1
}

# 3. Install/Upgrade Dependencies from requirements.txt
Write-Host "[QCOIN] Installing Python dependencies from requirements.txt..."
& $PythonExe -m pip install --upgrade --quiet pip
& $PythonExe -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "[QCOIN] FATAL: Failed to install Python dependencies." -ForegroundColor Red
    exit 1
}


# --- Start Services as Background Jobs ---
Write-Host "[QCOIN] Starting services in the background..." -ForegroundColor Cyan

# Start Backend API (Flask)
$apiJob = Start-Job -Name "QCoinAPI" -ScriptBlock {
    param($project, $py)
    # Set the working directory INSIDE the job before executing the script
    Set-Location $project
    # We redirect stderr to stdout to capture all output in the job stream
    & $py main.py 2>&1
} -ArgumentList $ProjectDir, $PythonExe

# Start Frontend Server
$feJob = Start-Job -Name "QCoinFE" -ScriptBlock {
    param($project, $py, $port)
    Set-Location $project
    & $py -m http.server $port 2>&1
} -ArgumentList $ProjectDir, $PythonExe, $FePort

# --- Professional-Grade Health Check ---
Write-Host "[QCOIN] Verifying services startup..." -ForegroundColor Cyan
Start-Sleep -Seconds 5

$jobs = @($apiJob, $feJob)
$failed = $false
foreach ($job in $jobs) {
    if ($job.State -ne 'Running') {
        Write-Host "[QCOIN] FATAL: Job '$($job.Name)' failed to start or crashed." -ForegroundColor Red
        Receive-Job $job
        $failed = $true
    }
}

if ($failed) {
    Write-Host "[QCOIN] One or more services failed to start. Please review the errors above." -ForegroundColor Red
    Get-Job | Stop-Job
    Get-Job | Remove-Job -Force
    exit 1
}

Write-Host "[QCOIN] Backend API and Frontend jobs are running successfully." -ForegroundColor Green


# --- Start Cloudflare Tunnel using the Token ---
Write-Host "[QCOIN] Starting Cloudflare Tunnel for app.welcome-back.online..." -ForegroundColor Cyan
Write-Host "[QCOIN] This window will now show tunnel logs. Press CTRL+C to stop everything."
# The tunnel will now use the configuration from the Cloudflare Dashboard, which correctly routes traffic to both the frontend and backend services.
cloudflared tunnel run --token $CloudflareToken


# --- Cleanup on Exit ---
trap {
    Write-Host "`n[QCOIN] Shutting down all services..." -ForegroundColor Cyan
    Get-Job | Stop-Job
    Get-Job | Remove-Job -Force
    Stop-Process -Name "cloudflared" -Force -ErrorAction SilentlyContinue
    Write-Host "[QCOIN] All services stopped." -ForegroundColor Green
    break
}

# Keep the script alive to hold the trap
while ($true) { Start-Sleep -Seconds 60 }


