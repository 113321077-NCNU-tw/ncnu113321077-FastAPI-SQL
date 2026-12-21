@echo off
setlocal
cd /d "%~dp0"

if "%APP_PORT%"=="" set "APP_PORT=7777"
echo Starting Auction Platform FastAPI Server on http://127.0.0.1:%APP_PORT% ...

if exist "%~dp0venv\Scripts\python.exe" (
    "%~dp0venv\Scripts\python.exe" "%~dp0main.py" %*
    exit /b %errorlevel%
)
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%~dp0main.py" %*
    exit /b %errorlevel%
)
where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0main.py" %*
    exit /b %errorlevel%
)
where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0main.py" %*
    exit /b %errorlevel%
)

echo [ERROR] Python executable not found in venv, .venv, or PATH.
exit /b 1
