@echo off
REM Start the PQB node (+miner) under the watchdog. Safe to re-run:
REM the watchdog refuses to start if one already holds the lock.
cd /d C:\BitCoin
start "PQB-Node" /min pythonw pqbit_watchdog.py --miner PQB35MBpSytSrL8ufbznr5R2fK2KSqodGmrJ --threads 4
echo PQB watchdog launched (minimized window). Check data\*.pid for PIDs.
