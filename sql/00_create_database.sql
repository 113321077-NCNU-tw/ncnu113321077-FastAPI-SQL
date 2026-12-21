/* =====================================================================
   00_create_database.sql  建立資料庫
   執行方式（由 CreateAuctionDB.bat 呼叫）：
     sqlcmd -S <Server> -E -f 65001 -v DBName="AuctionDB" ResetDB="0" -i 00_create_database.sql
   ResetDB = 1 時會「刪除」既有資料庫後重建（開發用，正式環境勿用）
   ===================================================================== */
USE master;
GO

IF DB_ID(N'$(DBName)') IS NOT NULL AND N'$(ResetDB)' = N'1'
BEGIN
    PRINT N'ResetDB=1：刪除既有資料庫 $(DBName)';
    ALTER DATABASE [$(DBName)] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
    DROP DATABASE [$(DBName)];
END
GO

IF DB_ID(N'$(DBName)') IS NULL
BEGIN
    PRINT N'建立資料庫 $(DBName)';
    CREATE DATABASE [$(DBName)];
END
ELSE
    PRINT N'資料庫 $(DBName) 已存在，略過建立';
GO

-- 讓 OPENJSON 等功能可用（SQL Server 2016+ 需相容層級 >= 130）
IF (SELECT compatibility_level FROM sys.databases WHERE name = N'$(DBName)') < 130
    ALTER DATABASE [$(DBName)] SET COMPATIBILITY_LEVEL = 130;
GO

-- 讀取時不被寫入鎖擋住（列表頁大量讀、出價頻繁寫的情境）
ALTER DATABASE [$(DBName)] SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;
GO
