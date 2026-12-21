@echo off
REM =====================================================================
REM  CreateAuctionDB.bat  一鍵建立競標平台資料庫
REM  用法：CreateAuctionDB.bat  [Server]  [DBName]  [ResetDB 0/1]
REM  例  ：CreateAuctionDB.bat  localhost\SQLEXPRESS  AuctionDB  1
REM  使用 Windows 驗證（-E）：目前登入 Windows 的帳號需是 SQL Server sysadmin
REM  API 帳號密碼從 ..\.env 讀取（DB_USER / DB_PASSWORD）
REM =====================================================================
setlocal
set SERVER=%~1
set DBNAME=%~2
set RESET=%~3
if "%SERVER%"=="" set SERVER=localhost\SQLEXPRESS
if "%DBNAME%"=="" set DBNAME=AuctionDB
if "%RESET%"=="" set RESET=0

for /f "usebackq tokens=1,* delims==" %%a in ("%~dp0..\.env") do (
  if "%%a"=="DB_USER" set APIUSER=%%b
  if "%%a"=="DB_PASSWORD" set APIPWD=%%b
)
if "%APIUSER%"=="" (echo [錯誤] 找不到 ..\.env 的 DB_USER，請先複製 .env.example 為 .env 並修改 & exit /b 1)

set "SQLCMD="
where sqlcmd >nul 2>&1
if not errorlevel 1 set "SQLCMD=sqlcmd"
if not defined SQLCMD if exist "%ProgramFiles%\SqlCmd\sqlcmd.exe" set "SQLCMD=%ProgramFiles%\SqlCmd\sqlcmd.exe"
if not defined SQLCMD if exist "%ProgramFiles%\Microsoft SQL Server\Client SDK\ODBC\170\Tools\Binn\SQLCMD.EXE" set "SQLCMD=%ProgramFiles%\Microsoft SQL Server\Client SDK\ODBC\170\Tools\Binn\SQLCMD.EXE"
if not defined SQLCMD (
  echo [錯誤] 找不到 sqlcmd，請先安裝 Microsoft SqlCmd 工具並加入 PATH
  exit /b 1
)

cd /d "%~dp0"
echo === Server=%SERVER%  DB=%DBNAME%  Reset=%RESET%  ApiUser=%APIUSER%
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" ResetDB="%RESET%" -i 00_create_database.sql || goto :err
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" -i 01_tables.sql || goto :err
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" -i 02_views.sql || goto :err
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" -i 03_procedures.sql || goto :err
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" ApiLogin="%APIUSER%" ApiPassword="%APIPWD%" -i 04_security.sql || goto :err
"%SQLCMD%" -S %SERVER% -E -C -b -v DBName="%DBNAME%" -i 05_seed.sql || goto :err
echo.
echo === 完成！可以在 SSMS 連線 %SERVER% 查看 %DBNAME%
exit /b 0

:err
echo.
echo [錯誤] 執行失敗，請看上面的訊息
exit /b 1
