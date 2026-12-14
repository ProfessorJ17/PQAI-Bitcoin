@echo off
REM Start the PQB node (+miner) under the watchdog. Safe to re-run:
REM the watchdog refuses to start if one already holds the lock.
REM Optional: pqbit_node.env (KEY=VALUE lines, gitignored) overrides
REM PQBIT_* settings — use it for PQBIT_MESH=1, PQBIT_PEERS, PQBIT_NODE_ID,
REM PQBIT_ROLE etc. so mesh config survives reboots.
cd /d C:\BitCoin
if exist pqbit_node.env (
    echo loading pqbit_node.env
    for /f "usebackq tokens=1,* delims==" %%A in ("pqbit_node.env") do (
        set "%%A=%%B"
    )
)
REM pythonw has no console — wrap in cmd /c so the watchdog's own
REM stdout/stderr land in data\logs\watchdog_run.log instead of void.
start "PQB-Node" /min cmd /c "pythonw pqbit_watchdog.py --miner PQBG9bxrdcnqbUTVTfsxqyhTpJFpD1P6UhMA --threads 1 1>>data\logs\watchdog_run.log 2>&1"
echo PQB watchdog launched (minimized window). Check data\*.pid for PIDs.
