@echo off
REM ============================================================
REM  PQB chain reset — RUN AS ADMINISTRATOR (right-click -> Run as admin)
REM  Archives the chain DB (nothing is deleted) and restarts fresh.
REM  Safe to re-run: if the node is already down it just archives.
REM ============================================================
setlocal
set "DATA=C:\BitCoin\data"
set "TS=%DATE:~-4%%DATE:~4,2%%DATE:~7,2%_%TIME:~0,2%%TIME:~3,2%"
set "TS=%TS: =0%"

echo [1/5] Stopping scheduled tasks...
schtasks /end /tn "PQB-Node" >nul 2>&1
schtasks /end /tn "PQB-Node-Keepalive" >nul 2>&1
schtasks /end /tn "PQB-Monitor" >nul 2>&1
schtasks /end /tn "PQB-Tunnel" >nul 2>&1
schtasks /change /tn "PQB-Node-Keepalive" /disable >nul 2>&1
schtasks /change /tn "PQB-Monitor" /disable >nul 2>&1

echo [2/5] Killing PQB pythonw processes (node+miner+watchdog)...
REM Only kill pythonw processes whose command line belongs to this
REM project — a blanket taskkill /IM pythonw.exe would murder unrelated
REM Python apps running on the same machine.
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -match 'BitCoin|pqbit' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 3 /nobreak >nul

echo [3/5] Archiving chain DB (kept as .pre-reset-%TS% — NOT deleted)...
cd /d "%DATA%"
if exist pqbit_chain.db (
    ren pqbit_chain.db pqbit_chain.db.pre-reset-%TS%
    echo     archived pqbit_chain.db
)
if exist pqbit_chain.db-wal ren pqbit_chain.db-wal pqbit_chain.db-wal.pre-reset-%TS%
if exist pqbit_chain.db-shm ren pqbit_chain.db-shm pqbit_chain.db-shm.pre-reset-%TS%
if exist pqbit_chain.db-journal ren pqbit_chain.db-journal pqbit_chain.db-journal.pre-reset-%TS%

echo [4/5] Restarting node (fresh genesis, Treasury re-seeded with RHD)...
schtasks /run /tn "PQB-Node"
schtasks /change /tn "PQB-Node-Keepalive" /enable >nul 2>&1
schtasks /change /tn "PQB-Monitor" /enable >nul 2>&1
schtasks /run /tn "PQB-Node-Keepalive"
schtasks /run /tn "PQB-Monitor"

echo [5/5] Done. Node boots fresh in ~15s. Check data\logs\node.log
endlocal
