/* =====================================================================
   04_security.sql  資料庫帳號與最小授權（Least Privilege）
   對應課程「SSMS – Run SQL (Add / Drop Users)」：
     課程範例用 sp_addlogin / sp_adduser（舊語法），這裡用新語法 CREATE LOGIN / CREATE USER
   設計：
     - API 帳號 $(ApiLogin) 只屬於 api_role
     - api_role 只能 SELECT vd_* views、EXECUTE sp_* procedures
     - 不能直接讀寫任何 table → 就算 API 被 SQL injection，也碰不到 PasswordHash 等欄位
     - views / SPs 與 tables 同為 dbo 擁有 → Ownership Chaining 讓它們可以存取 tables
   ===================================================================== */
USE master;
GO
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'$(ApiLogin)')
BEGIN
    CREATE LOGIN [$(ApiLogin)] WITH PASSWORD = N'$(ApiPassword)',
        DEFAULT_DATABASE = [$(DBName)], CHECK_POLICY = ON, CHECK_EXPIRATION = OFF;
    PRINT N'已建立 login $(ApiLogin)';
END
ELSE
BEGIN
    ALTER LOGIN [$(ApiLogin)] WITH PASSWORD = N'$(ApiPassword)';
    PRINT N'login $(ApiLogin) 已存在，已更新密碼';
END
GO

USE [$(DBName)];
GO
IF DATABASE_PRINCIPAL_ID(N'$(ApiLogin)') IS NULL
    CREATE USER [$(ApiLogin)] FOR LOGIN [$(ApiLogin)];
GO
IF DATABASE_PRINCIPAL_ID(N'api_role') IS NULL
    CREATE ROLE api_role;
GO
IF IS_ROLEMEMBER(N'api_role', N'$(ApiLogin)') = 0
    ALTER ROLE api_role ADD MEMBER [$(ApiLogin)];
GO

-- 授權：所有 vd_ 開頭的 view 可 SELECT，所有 sp_ 開頭的 procedure 可 EXECUTE
-- （usp_ 開頭是內部用 procedure，不授權）
DECLARE @sql nvarchar(max) = N'';
SELECT @sql += N'GRANT SELECT ON dbo.' + QUOTENAME(name) + N' TO api_role;' + CHAR(10)
  FROM sys.views WHERE name LIKE N'vd[_]%';
SELECT @sql += N'GRANT EXECUTE ON dbo.' + QUOTENAME(name) + N' TO api_role;' + CHAR(10)
  FROM sys.procedures WHERE name LIKE N'sp[_]%';
EXEC sys.sp_executesql @sql;
PRINT N'已授權 api_role：';
PRINT @sql;
GO

-- 檢查：列出 api_role 的所有權限（應該只有 views 的 SELECT 與 procedures 的 EXECUTE）
SELECT pr.name AS principal, pe.permission_name, o.type_desc, o.name AS object_name
  FROM sys.database_permissions pe
  JOIN sys.database_principals pr ON pr.principal_id = pe.grantee_principal_id
  JOIN sys.objects o ON o.object_id = pe.major_id
 WHERE pr.name = N'api_role'
 ORDER BY o.type_desc, o.name;
GO
