@echo off
REM Stop the PQB node + miner gracefully via their PID files.
REM NEVER taskkill by image name (python.exe) — that kills unrelated
REM processes. PID files in data\ are written by the watchdog
REM (names: node.pid, miner.pid).
setlocal enabledelayedexpansion
set "DATA=C:\BitCoin\data"
for %%F in (node miner) do (
    set "PIDFILE=%DATA%\%%F.pid"
    if exist "!PIDFILE!" (
        set /p PID=<"!PIDFILE!"
        echo stopping %%F pid=!PID!
        REM /F required: children run under pythonw.exe (no console),
        REM and plain taskkill /PID can't signal them
        taskkill /PID !PID! /F >nul 2>&1
        del "!PIDFILE!" >nul 2>&1
    )
)
echo done. If the watchdog window is still open, close it or Ctrl+C it.
endlocal
