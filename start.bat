@echo off
setlocal
cd /d "%~dp0"
if "%APP_PORT%"=="" set "APP_PORT=7777"
start "" "http://127.0.0.1:%APP_PORT%"
call "%~dp0run.bat" %*
exit /b %errorlevel%
