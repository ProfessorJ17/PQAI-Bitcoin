param()

$ErrorActionPreference = 'Stop'

# Move to project dir
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

Write-Host "[QCOIN] Restarting backend API..." -ForegroundColor Cyan

# Kill any running python main.py
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'main.py' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Ensure venv
if (-not (Test-Path ".venv")) {
  py -3 -m venv .venv --upgrade-deps
}

# Start API in a new window using venv
$apiCmd = "cd `"$ProjectDir`"; `"$ProjectDir\.venv\Scripts\Activate.ps1`"; python main.py"
Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $apiCmd

Write-Host "[QCOIN] API restart triggered. Logs: $ProjectDir\logs\qcoin.log" -ForegroundColor Green



