@echo off
setlocal
cd /d "%~dp0.."

if "%~1"=="" (
    set "LABEL=manual"
) else (
    set "LABEL=%~1"
)
if "%DB_SERVER%"=="" set "DB_SERVER=localhost\SQLEXPRESS"

set "PY_CMD="
if exist "venv\Scripts\python.exe" set "PY_CMD=venv\Scripts\python.exe"
if not defined PY_CMD if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
if not defined PY_CMD (
    where python >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [ERROR] Python executable not found in venv, .venv, or PATH.
    exit /b 1
)

echo === Rebuild and Seed AuctionDB_Perf (%LABEL%) on %DB_SERVER% ===
pushd sql
call CreateAuctionDB.bat "%DB_SERVER%" AuctionDB_Perf 1
if errorlevel 1 (
    popd
    exit /b 1
)
popd

"%PY_CMD%" perf\seed_perf_db.py
if errorlevel 1 exit /b 1

echo === Run 2000-VU (Max 500 Concurrent) Benchmark (%LABEL%) ===
"%PY_CMD%" -u perf\run_benchmark.py --label "%LABEL%" --workers 8 --locust-workers 4 --max-users 2000 --max-inflight 500 --pool-size 12 --max-overflow 12 --anyio-threads 60 --request-log false --close-job false
exit /b %errorlevel%
