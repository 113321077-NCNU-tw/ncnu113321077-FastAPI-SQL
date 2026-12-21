/* =====================================================================
   03_procedures.sql  Function + Stored Procedures（所有「寫入」都走 SP）
   錯誤碼慣例：THROW 50000 + HTTP 狀態碼，API 直接轉成對應的 HTTP 回應
       50400 輸入錯誤 / 50401 未登入 / 50403 沒有權限 / 50404 找不到 / 50409 狀態衝突
   交易：每個 SP 自己管理交易（BEGIN TRAN ... COMMIT），API 端使用 autocommit
   ===================================================================== */
USE [$(DBName)];
GO

/* =====================================================================
   0. 共用：寫稽核日誌（usp_ 開頭 = 內部用，不授權給 API 帳號）
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.usp_WriteAudit
    @MemberID int, @Action varchar(40), @TargetType varchar(20), @TargetID bigint,
    @Detail nvarchar(400) = NULL, @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    INSERT dbo.AuditLog (MemberID, Action, TargetType, TargetID, Detail, ClientIP)
    VALUES (@MemberID, @Action, @TargetType, @TargetID, @Detail, @ClientIP);
END
GO

/* =====================================================================
   1. 會員
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_RegisterMember
    @Account varchar(30), @Email varchar(254), @DisplayName nvarchar(30),
    @PasswordHash varchar(100), @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @MemberID int;
    IF EXISTS (SELECT 1 FROM dbo.Member WHERE Account = @Account)
        THROW 50409, N'此帳號已被註冊', 1;
    IF EXISTS (SELECT 1 FROM dbo.Member WHERE Email = @Email)
        THROW 50409, N'此 Email 已被註冊', 1;

    BEGIN TRY
        BEGIN TRAN;
        INSERT dbo.Member (Account, Email, DisplayName, PasswordHash)
        VALUES (@Account, @Email, @DisplayName, @PasswordHash);
        SET @MemberID = SCOPE_IDENTITY();
        EXEC dbo.usp_WriteAudit @MemberID, 'Register', 'Member', @MemberID, NULL, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        IF ERROR_NUMBER() IN (2601, 2627) THROW 50409, N'帳號或 Email 已被註冊', 1;  -- 併發註冊撞 UNIQUE
        THROW;
    END CATCH

    SELECT @MemberID AS MemberID;
END
GO

-- 唯一會回傳 PasswordHash 的地方：只給登入流程用，比對在 API 端用 bcrypt 做
CREATE OR ALTER PROCEDURE dbo.sp_GetMemberForLogin
    @Account varchar(30)
AS
BEGIN
    SET NOCOUNT ON;
    SELECT M.MemberID, M.Account, M.DisplayName, M.PasswordHash, M.Status, R.RoleName
      FROM dbo.Member M JOIN dbo.Role R ON R.RoleID = M.RoleID
     WHERE M.Account = @Account;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_RecordLogin
    @MemberID int = NULL, @Account varchar(30), @Success bit, @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    IF @Success = 1
        UPDATE dbo.Member SET LastLoginAt = SYSUTCDATETIME() WHERE MemberID = @MemberID;
    DECLARE @act varchar(40) = CASE WHEN @Success = 1 THEN 'LoginSuccess' ELSE 'LoginFailed' END;
    DECLARE @detail nvarchar(400) = CONCAT(N'account=', @Account);
    EXEC dbo.usp_WriteAudit @MemberID, @act, 'Member', @MemberID, @detail, @ClientIP;
    SELECT @Success AS Recorded;
END
GO

-- 每個需要登入的 request 都會查：JWT 簽章正確之外，帳號還要存在且未停權
CREATE OR ALTER PROCEDURE dbo.sp_GetMemberByID
    @MemberID int
AS
BEGIN
    SET NOCOUNT ON;
    SELECT M.MemberID, M.Account, M.DisplayName, M.Email, M.Status, R.RoleName, M.CreatedAt, M.LastLoginAt
      FROM dbo.Member M JOIN dbo.Role R ON R.RoleID = M.RoleID
     WHERE M.MemberID = @MemberID;
END
GO

/* =====================================================================
   1.5. 規格容錯正規化、多語系同義詞與單位換算函數
   ===================================================================== */
-- 保留關鍵字語素，去除空白 / 標點 / 全形英數差異
CREATE OR ALTER FUNCTION dbo.fn_CompactSpecToken (@Input nvarchar(1000))
RETURNS nvarchar(1000)
WITH SCHEMABINDING
AS
BEGIN
    IF @Input IS NULL RETURN NULL;
    DECLARE @s nvarchar(1000) = UPPER(LTRIM(RTRIM(@Input)) COLLATE Chinese_Taiwan_Stroke_CI_AI);
    SET @s = TRANSLATE(@s,
        N'ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ０１２３４５６７８９　－＿／（）［］：，、。＋',
        N'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_/()[]:, .+');
    SET @s = REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
             REPLACE(REPLACE(REPLACE(REPLACE(
             @s, N' ', N''), CHAR(9), N''), CHAR(10), N''), CHAR(13), N''),
             N'-', N''), N'_', N''), N'/', N''), N'(', N''), N')', N''), N'.', N''),
             N'[', N''), N']', N''), N':', N''), N'+', N'');
    SET @s = REPLACE(@s, N',', N'');
    RETURN NULLIF(@s, N'');
END
GO

-- 進一步移除常見多語系贅詞（腳位 / 接環 / 卡口 / マウント / SOCKET / MOUNT 等）
CREATE OR ALTER FUNCTION dbo.fn_NormalizeSpecToken (@Input nvarchar(1000))
RETURNS nvarchar(1000)
WITH SCHEMABINDING
AS
BEGIN
    IF @Input IS NULL RETURN NULL;
    DECLARE @s nvarchar(1000) = UPPER(LTRIM(RTRIM(@Input)) COLLATE Chinese_Taiwan_Stroke_CI_AI);
    SET @s = TRANSLATE(@s,
        N'ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ０１２３４５６７８９　－＿／（）［］：，、。＋',
        N'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_/()[]:, .+');
    SET @s = REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
             REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
             @s, N' ', N''), CHAR(9), N''), CHAR(10), N''), CHAR(13), N''),
             N'-', N''), N'_', N''), N'/', N''), N'(', N''), N')', N''), N'.', N''),
             N'[', N''), N']', N''), N':', N''), N'+', N''), N',', N'');
    IF @s = N'' RETURN NULL;
    SET @s = REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
             @s, N'SOCKET', N''), N'MOUNT', N''), N'マウント', N''), N'腳位', N''), N'針腳', N''),
             N'接環', N''), N'卡口', N''), N'熱靴', N''), N'記憶體', N''), N'規格', N'');
    RETURN NULLIF(@s, N'');
END
GO

-- 數值解析與單位自動換算（支援同義詞/簡稱型號查詢 + 例如 33.5 公分 → 335 mm、0.75kW → 750 W）
CREATE OR ALTER FUNCTION dbo.fn_ParseSpecNumber (@SpecKey varchar(40), @RawInput nvarchar(200))
RETURNS TABLE
AS
RETURN
WITH hint_match AS (
    SELECT TOP (1) 1 AS IsGpuHint
      FROM dbo.SpecSynonym S
     WHERE S.SpecKey = @SpecKey
       AND S.MatchType = N'顯卡僅提示'
       AND dbo.fn_CompactSpecToken(@RawInput) IS NOT NULL
       AND (
             S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_CompactSpecToken(@RawInput) COLLATE Chinese_Taiwan_Stroke_CI_AI
          OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_NormalizeSpecToken(@RawInput) COLLATE Chinese_Taiwan_Stroke_CI_AI
       )
), syn_match AS (
    SELECT TOP (1)
           TRY_CONVERT(decimal(10,2), S.CanonicalValue) AS SynNum,
           CONCAT(S.MatchType, N'「', S.Keyword, N'」→ ', S.CanonicalValue) AS SynNote
      FROM dbo.SpecSynonym S
     WHERE S.SpecKey = @SpecKey
       AND S.MatchType <> N'顯卡僅提示'
       AND TRY_CONVERT(decimal(10,2), S.CanonicalValue) IS NOT NULL
       AND dbo.fn_CompactSpecToken(@RawInput) IS NOT NULL
       AND (
             S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_CompactSpecToken(@RawInput) COLLATE Chinese_Taiwan_Stroke_CI_AI
          OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_NormalizeSpecToken(@RawInput) COLLATE Chinese_Taiwan_Stroke_CI_AI
       )
     ORDER BY LEN(S.NormKeyword) DESC, S.SynonymID ASC
), cleaned AS (
    SELECT LTRIM(RTRIM(TRANSLATE(ISNULL(@RawInput, N''),
               N'０１２３４５６７８９．　，',
               N'0123456789.  '))) AS s
), pos AS (
    SELECT s,
           CASE WHEN LEFT(s, 1) = N'-' THEN 0
                ELSE PATINDEX(N'%[0-9]%' COLLATE Latin1_General_BIN2, s)
           END AS p1
      FROM cleaned
), sub AS (
    SELECT s, p1,
           CASE WHEN p1 > 0 AND (p1 = 1 OR SUBSTRING(s, p1 - 1, 1) COLLATE Latin1_General_BIN2 NOT LIKE N'[A-Za-z-]')
                THEN SUBSTRING(s, p1, 50) ELSE N'' END AS tail
      FROM pos
), split AS (
    SELECT tail,
           PATINDEX(N'%[^0-9.]%' COLLATE Latin1_General_BIN2, tail + N' ') AS sep_pos
      FROM sub
), numstr AS (
    SELECT CASE WHEN LEN(tail) > 0 AND sep_pos > 1
                THEN TRY_CONVERT(decimal(10,2), LEFT(tail, sep_pos - 1))
           END AS raw_num,
           UPPER(LTRIM(SUBSTRING(tail, sep_pos, 30)) COLLATE Chinese_Taiwan_Stroke_CI_AI) AS us
      FROM split
), mult AS (
    SELECT raw_num,
           CASE
             WHEN raw_num IS NULL THEN NULL
             WHEN @SpecKey IN ('gpu_length_mm', 'case_max_gpu_length_mm')
                  AND (us LIKE N'CM%' OR us LIKE N'%公分%' OR us LIKE N'%厘米%')
                  THEN 10.0
             WHEN @SpecKey IN ('gpu_length_mm', 'case_max_gpu_length_mm')
                  AND (us = N'M' OR us LIKE N'M[^M]%' OR us LIKE N'公尺%') AND raw_num < 5
                  THEN 1000.0
             WHEN @SpecKey IN ('psu_watt', 'gpu_recommended_psu_w', 'cpu_tdp_w')
                  AND (us LIKE N'KW%' OR us LIKE N'%千瓦%')
                  THEN 1000.0
             WHEN @SpecKey = 'ram_capacity_gb' AND us LIKE N'TB%'
                  THEN 1024.0
             WHEN @SpecKey = 'tripod_load_kg'
                  AND (us LIKE N'%公克%' OR (us LIKE N'G%' AND us NOT LIKE N'KG%' AND raw_num >= 100))
                  THEN 0.001
             ELSE 1.0
           END AS factor,
           CASE
             WHEN raw_num IS NULL THEN NULL
             WHEN @SpecKey IN ('gpu_length_mm', 'case_max_gpu_length_mm')
                  AND (us LIKE N'CM%' OR us LIKE N'%公分%' OR us LIKE N'%厘米%')
                  THEN N'單位換算 cm/公分 → mm'
             WHEN @SpecKey IN ('gpu_length_mm', 'case_max_gpu_length_mm')
                  AND (us = N'M' OR us LIKE N'M[^M]%' OR us LIKE N'公尺%') AND raw_num < 5
                  THEN N'單位換算 m/公尺 → mm'
             WHEN @SpecKey IN ('psu_watt', 'gpu_recommended_psu_w', 'cpu_tdp_w')
                  AND (us LIKE N'KW%' OR us LIKE N'%千瓦%')
                  THEN N'單位換算 kW/千瓦 → W'
             WHEN @SpecKey = 'ram_capacity_gb' AND us LIKE N'TB%'
                  THEN N'單位換算 TB → GB'
             WHEN @SpecKey = 'tripod_load_kg'
                  AND (us LIKE N'%公克%' OR (us LIKE N'G%' AND us NOT LIKE N'KG%' AND raw_num >= 100))
                  THEN N'單位換算 g/公克 → kg'
             ELSE NULL
           END AS UnitNote
      FROM numstr
)
SELECT CASE WHEN EXISTS (SELECT 1 FROM hint_match) THEN NULL
            ELSE COALESCE((SELECT SynNum FROM syn_match), TRY_CONVERT(decimal(10,2), raw_num * factor))
       END AS ParsedNum,
       CASE WHEN EXISTS (SELECT 1 FROM hint_match) THEN NULL
            ELSE COALESCE((SELECT SynNote FROM syn_match), UnitNote)
       END AS UnitNote
  FROM mult;
GO

-- 文字規格標準化（容錯空白/全形/大小寫 + 多語系同義詞與型號關鍵字映射）
CREATE OR ALTER FUNCTION dbo.fn_CanonicalizeSpecText (@SpecKey varchar(40), @RawInput nvarchar(200))
RETURNS TABLE
AS
RETURN
WITH norm AS (
    SELECT LTRIM(RTRIM(@RawInput)) AS RawTrim,
           dbo.fn_CompactSpecToken(@RawInput) AS CompactIn,
           dbo.fn_NormalizeSpecToken(@RawInput) AS NormIn
), syn AS (
    SELECT TOP (1)
           S.CanonicalValue,
           S.Keyword,
           S.MatchType,
           CASE WHEN S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = norm.NormIn COLLATE Chinese_Taiwan_Stroke_CI_AI
                  OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = norm.CompactIn COLLATE Chinese_Taiwan_Stroke_CI_AI
                THEN 1 ELSE 2 END AS MatchTier
      FROM norm
      JOIN dbo.SpecSynonym S
        ON S.SpecKey = @SpecKey
       AND norm.NormIn IS NOT NULL
       AND (
             S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = norm.NormIn COLLATE Chinese_Taiwan_Stroke_CI_AI
          OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = norm.CompactIn COLLATE Chinese_Taiwan_Stroke_CI_AI
          OR (
               (
                 (
                   LEN(S.NormKeyword) >= 3
                   AND PATINDEX(N'%[^0-9]%' COLLATE Latin1_General_BIN2, S.NormKeyword) > 0
                   AND S.NormKeyword COLLATE Latin1_General_BIN2 NOT LIKE N'R[3579][0-9][0-9][0-9]%'
                   AND S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI NOT IN (N'7600X', N'7700X', N'7900X')
                 )
                 OR UNICODE(LEFT(S.NormKeyword, 1)) > 127
                 OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI IN (N'D4', N'D5')
               )
               AND (
                    norm.NormIn COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                 OR norm.CompactIn COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
               )
             )
       )
     ORDER BY MatchTier ASC,
              CASE WHEN S.MatchType = N'晶片組推論' THEN 1 ELSE 0 END ASC,
              LEN(S.NormKeyword) DESC, S.SynonymID ASC
)
SELECT COALESCE(syn.CanonicalValue, norm.RawTrim) AS CanonicalValue,
       dbo.fn_NormalizeSpecToken(COALESCE(syn.CanonicalValue, norm.RawTrim)) AS NormValue,
       syn.Keyword AS MatchedKeyword,
       CASE
         WHEN syn.CanonicalValue IS NOT NULL
              AND syn.CanonicalValue COLLATE Chinese_Taiwan_Stroke_CI_AI <> norm.RawTrim COLLATE Chinese_Taiwan_Stroke_CI_AI
              THEN CONCAT(syn.MatchType, N'「', norm.RawTrim, N'」→「', syn.CanonicalValue, N'」')
         WHEN syn.CanonicalValue IS NOT NULL
              AND syn.CanonicalValue COLLATE Latin1_General_BIN2 <> norm.RawTrim COLLATE Latin1_General_BIN2
              THEN CONCAT(N'大小寫/全形/空白容錯「', norm.RawTrim, N'」→「', syn.CanonicalValue, N'」')
         ELSE NULL
       END AS MatchNote
  FROM norm
  OUTER APPLY syn;
GO

/* =====================================================================
   2. 刊登：一次交易內建立 Item + ItemSpec + ItemImage + Auction
      @SpecsJson  = '[{"key":"cpu_socket","value":"AM5"}, ...]'
      @ImagesJson = '["https://...", "https://..."]'
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_CreateAuction
    @SellerID int, @CategoryID int, @Title nvarchar(100), @Description nvarchar(2000),
    @ItemCondition varchar(10), @OriginalBrand nvarchar(50), @OriginalModel nvarchar(100),
    @OriginalURL varchar(400), @StartPrice int, @ReservePrice int = NULL, @BidIncrement int = 50,
    @DurationMinutes int, @SpecsJson nvarchar(max) = N'[]', @ImagesJson nvarchar(max) = N'[]',
    @ClientIP varchar(45) = NULL, @IsTest bit = 0, @BiddingPaused bit = NULL,
    @ExtendWindowSec int = 120, @ExtendSec int = 120, @MaxExtendCount int = 30,
    @NewAuctionID int = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @ItemID int;
    SET @IsTest = ISNULL(@IsTest, 0);
    SET @BiddingPaused = ISNULL(@BiddingPaused, @IsTest);
    SET @ExtendWindowSec = ISNULL(@ExtendWindowSec, 120);
    SET @ExtendSec = ISNULL(@ExtendSec, 120);
    SET @MaxExtendCount = ISNULL(@MaxExtendCount, 30);

    /* ---- 驗證（在交易外先擋掉，減少鎖定時間） ---- */
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @SellerID AND Status = 'Active')
        THROW 50403, N'帳號已停權，無法刊登', 1;
    IF (@IsTest = 1 OR @BiddingPaused = 1)
       AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @SellerID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'僅管理員可建立測試用商品或設定暫停競標', 1;
    IF NOT EXISTS (SELECT 1 FROM dbo.Category WHERE CategoryID = @CategoryID)
        THROW 50400, N'分類不存在', 1;
    IF EXISTS (SELECT 1 FROM dbo.Category WHERE ParentID = @CategoryID)
        THROW 50400, N'請選擇最細的分類（葉節點）', 1;
    IF @DurationMinutes NOT BETWEEN 1 AND 14 * 24 * 60
        THROW 50400, N'拍賣時間需介於 1 分鐘到 14 天', 1;
    IF @ExtendWindowSec NOT BETWEEN 0 AND 3600 OR @ExtendSec NOT BETWEEN 0 AND 3600 OR @MaxExtendCount NOT BETWEEN 0 AND 100
        THROW 50400, N'延標參數設定超出允許範圍', 1;
    IF ISJSON(@SpecsJson) = 0 OR ISJSON(@ImagesJson) = 0
        THROW 50400, N'規格或圖片格式錯誤', 1;

    DECLARE @specs TABLE (SpecKey varchar(40) PRIMARY KEY, RawValue nvarchar(100));
    INSERT @specs (SpecKey, RawValue)
    SELECT [key], LTRIM(RTRIM([value]))
      FROM OPENJSON(@SpecsJson) WITH ([key] varchar(40) '$.key', [value] nvarchar(100) '$.value')
     WHERE NULLIF(LTRIM(RTRIM([value])), N'') IS NOT NULL;

    -- 規格必須屬於此分類（或祖先分類）可用的規格
    IF EXISTS (SELECT 1 FROM @specs s
                WHERE NOT EXISTS (SELECT 1 FROM dbo.vd_categoryspec v
                                   WHERE v.cid = @CategoryID AND v.SpecKey = s.SpecKey))
        THROW 50400, N'含有此分類不適用的規格欄位', 1;
    -- 必填規格不可缺
    IF EXISTS (SELECT 1 FROM dbo.vd_categoryspec v
                WHERE v.cid = @CategoryID AND v.IsRequired = 1
                  AND NOT EXISTS (SELECT 1 FROM @specs s WHERE s.SpecKey = v.SpecKey))
        THROW 50400, N'缺少必填規格（相容性檢查需要）', 1;
    -- 數值型規格必須是數字（支援含單位與單位換算，例如 650W、33公分）
    IF EXISTS (SELECT 1
                 FROM @specs s
                 JOIN dbo.SpecDefinition d ON d.SpecKey = s.SpecKey
                OUTER APPLY dbo.fn_ParseSpecNumber(s.SpecKey, s.RawValue) p
                WHERE d.DataType = 'number' AND p.ParsedNum IS NULL)
        THROW 50400, N'數值規格請填數字', 1;

    DECLARE @images TABLE (Seq int IDENTITY(0,1), ImageURL varchar(400));
    INSERT @images (ImageURL) SELECT CONVERT(varchar(400), [value]) FROM OPENJSON(@ImagesJson);
    IF (SELECT COUNT(*) FROM @images) > 8
        THROW 50400, N'圖片最多 8 張', 1;
    IF EXISTS (SELECT 1 FROM @images WHERE ImageURL NOT LIKE 'https://_%')
        THROW 50400, N'圖片網址必須是 https://', 1;

    DECLARE @now datetime2(3) = SYSUTCDATETIME();
    DECLARE @end datetime2(3) = DATEADD(MINUTE, @DurationMinutes, @now);

    BEGIN TRY
        BEGIN TRAN;
        INSERT dbo.Item (SellerID, CategoryID, Title, Description, ItemCondition,
                         OriginalBrand, OriginalModel, OriginalURL, IsTest)
        VALUES (@SellerID, @CategoryID, @Title, @Description, @ItemCondition,
                @OriginalBrand, @OriginalModel, @OriginalURL, @IsTest);
        SET @ItemID = SCOPE_IDENTITY();

        INSERT dbo.ItemSpec (ItemID, SpecKey, ValueText, ValueNum)
        SELECT @ItemID, s.SpecKey,
               CASE WHEN d.DataType = 'text'   THEN c.CanonicalValue END,
               CASE WHEN d.DataType = 'number' THEN p.ParsedNum END
          FROM @specs s
          JOIN dbo.SpecDefinition d ON d.SpecKey = s.SpecKey
         OUTER APPLY dbo.fn_CanonicalizeSpecText(s.SpecKey, s.RawValue) c
         OUTER APPLY dbo.fn_ParseSpecNumber(s.SpecKey, s.RawValue) p;

        INSERT dbo.ItemImage (ItemID, ImageURL, SortOrder)      -- 預設 Pending，審核通過才公開
        SELECT @ItemID, ImageURL, Seq FROM @images;

        INSERT dbo.Auction (ItemID, StartPrice, ReservePrice, BidIncrement, StartTime, EndTime, OriginalEndTime,
                            ExtendWindowSec, ExtendSec, MaxExtendCount, BiddingPaused)
        VALUES (@ItemID, @StartPrice, @ReservePrice, @BidIncrement, @now, @end, @end,
                @ExtendWindowSec, @ExtendSec, @MaxExtendCount, @BiddingPaused);
        SET @NewAuctionID = SCOPE_IDENTITY();

        EXEC dbo.usp_WriteAudit @SellerID, 'CreateAuction', 'Auction', @NewAuctionID, @Title, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH

    SELECT @NewAuctionID AS AuctionID, @ItemID AS ItemID, @end AS EndTime, @IsTest AS IsTest, @BiddingPaused AS BiddingPaused;
END
GO

/* =====================================================================
   3. 出價（核心：多人同時出價時維持一致性）
      - UPDLOCK + HOLDLOCK 鎖住「這一場」拍賣的那一列：同一場的出價排隊執行，
        不同場的拍賣互不影響
      - 檢查 → 新增 Bid → 更新 Auction 在同一個交易內完成
      - 延標：結標前 ExtendWindowSec 秒內出價 → 結標時間改為「現在 + ExtendSec」
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_PlaceBid
    @AuctionID int, @BidderID int, @Amount int, @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;

    DECLARE @Status varchar(10), @EndTime datetime2(3), @CurrentPrice int, @StartPrice int,
            @Increment int, @SellerID int, @WindowSec int = 0, @ExtendSec int = 0,
            @ExtendCount int = 0, @MaxExtend int = 0, @BidCount int = 0,
            @IsTest bit, @BiddingPaused bit,
            @LastBidTime datetime2(3) = NULL, @WindowBasePrice int = NULL, @WindowStartTime datetime2(3) = NULL,
            @MinBid int, @BidID bigint, @NewEnd datetime2(3), @Extended bit = 0,
            @now datetime2(3), @msg nvarchar(200), @detail nvarchar(400);

    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @BidderID AND Status = 'Active')
        THROW 50403, N'帳號已停權，無法出價', 1;

    -- Lock-Free Monotonic Pre-Check：價格已確定低於當前最高價+加價時，免持 UPDLOCK 直接記錄並拒絕
    SELECT @Status = A.Status, @EndTime = A.EndTime, @CurrentPrice = A.CurrentPrice,
           @StartPrice = A.StartPrice, @Increment = A.BidIncrement, @SellerID = I.SellerID,
           @BidCount = A.BidCount, @ExtendCount = A.ExtendCount,
           @IsTest = I.IsTest, @BiddingPaused = A.BiddingPaused,
           @LastBidTime = A.LastBidTime, @WindowBasePrice = A.WindowBasePrice, @WindowStartTime = A.WindowStartTime
      FROM dbo.Auction A
      JOIN dbo.Item I ON I.ItemID = A.ItemID
     WHERE A.AuctionID = @AuctionID;

    SET @now = SYSUTCDATETIME();
    IF @Status IS NOT NULL AND @CurrentPrice IS NOT NULL
    BEGIN
        SET @MinBid = @CurrentPrice + @Increment;
        IF @Status = 'Active' AND @BiddingPaused = 0 AND @now < @EndTime AND @SellerID <> @BidderID
           AND (@IsTest = 0 OR EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @BidderID AND RoleID = 1))
           AND @Amount < @MinBid
        BEGIN
            DECLARE @PreBase int = @StartPrice,
                    @PreDeltaMs bigint = NULL,
                    @PreJump int = 0,
                    @PreRapid bit = 0,
                    @PreFailureID bigint = NULL,
                    @PreUserFailCount int = 0;

            IF @LastBidTime IS NULL
                SELECT TOP (1) @LastBidTime = B.BidTime
                  FROM dbo.Bid B
                 WHERE B.AuctionID = @AuctionID
                 ORDER BY B.Amount DESC;

            IF @LastBidTime IS NOT NULL
            BEGIN
                SET @PreDeltaMs = DATEDIFF_BIG(MILLISECOND, @LastBidTime, @now);
                IF @PreDeltaMs < 0 SET @PreDeltaMs = 0;
            END;

            SET @PreBase = CASE
                WHEN @WindowStartTime IS NOT NULL AND DATEDIFF_BIG(MILLISECOND, @WindowStartTime, @now) <= 2000 AND @WindowBasePrice IS NOT NULL
                THEN @WindowBasePrice
                ELSE ISNULL(@CurrentPrice, @StartPrice)
            END;
            SET @PreJump = CASE WHEN @CurrentPrice > @PreBase THEN @CurrentPrice - @PreBase ELSE 0 END;

            IF @PreDeltaMs IS NOT NULL
               AND @PreDeltaMs <= 2000
               AND (
                     @PreJump >= @Increment * 5
                  OR (@PreBase > 0 AND CAST(@PreJump AS bigint) * 5 >= @PreBase)
                  OR (@CurrentPrice - @Amount >= @Increment * 5)
               )
                SET @PreRapid = 1;

            IF @PreRapid = 1
                SET @msg = CONCAT(
                    N'有人於 ', @PreDeltaMs, N' ms 前大幅加價至 ',
                    @CurrentPrice, N' 元（跳漲 ', ISNULL(@PreJump, 0),
                    N' 元），您的出價 ', @Amount, N' 元未達最低門檻，本次競標失敗，出價需至少 ',
                    @MinBid, N' 元'
                );
            ELSE
                SET @msg = CONCAT(
                    N'出價需至少 ', @MinBid, N' 元（目前最高 ',
                    ISNULL(@CurrentPrice, 0), N' 元，可能已被其他人超越），本次競標失敗'
                );

            BEGIN TRY
                BEGIN TRAN;
                INSERT dbo.BidFailureLog
                    (AuctionID, BidderID, AttemptAmount, CurrentPrice, MinNextBid,
                     PrevBidDeltaMs, PriceJumpAmount, IsRapidJumpOutbid, FailReason, FailedAt, ClientIP)
                VALUES
                    (@AuctionID, @BidderID, @Amount, @CurrentPrice, @MinBid,
                     @PreDeltaMs, @PreJump, @PreRapid, @msg, @now, @ClientIP);
                SET @PreFailureID = SCOPE_IDENTITY();

                SELECT @PreUserFailCount = COUNT(*)
                  FROM dbo.BidFailureLog
                 WHERE AuctionID = @AuctionID AND BidderID = @BidderID;

                SET @detail = CONCAT(
                    N'attempt=', @Amount, N' min=', @MinBid,
                    CASE WHEN @PreRapid = 1
                         THEN CONCAT(N' rapid_jump delta_ms=', @PreDeltaMs, N' jump=', @PreJump)
                         ELSE N'' END
                );
                EXEC dbo.usp_WriteAudit @BidderID, 'PlaceBidFailed', 'Auction', @AuctionID, @detail, @ClientIP;
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT > 0 ROLLBACK;
                THROW;
            END CATCH

            SELECT CAST(0 AS bit)     AS Accepted,
                   @AuctionID         AS AuctionID,
                   @PreFailureID      AS FailureID,
                   @PreUserFailCount  AS UserFailureCount,
                   @PreRapid          AS IsRapidJumpOutbid,
                   @PreDeltaMs        AS PrevBidDeltaMs,
                   @PreJump           AS PriceJumpAmount,
                   @Amount            AS AttemptAmount,
                   @CurrentPrice      AS CurrentPrice,
                   @MinBid            AS MinNextBid,
                   @Increment         AS BidIncrement,
                   @BidCount          AS BidCount,
                   @EndTime           AS EndTime,
                   @ExtendCount       AS ExtendCount,
                   @Status            AS Status,
                   @msg               AS Message;
            RETURN;
        END
    END

    SET @Status = NULL;
    SET @LastBidTime = NULL;
    SET @WindowBasePrice = NULL;
    SET @WindowStartTime = NULL;

    BEGIN TRY
        BEGIN TRAN;

        SELECT @Status = A.Status, @EndTime = A.EndTime, @CurrentPrice = A.CurrentPrice,
               @StartPrice = A.StartPrice, @Increment = A.BidIncrement, @SellerID = I.SellerID,
               @WindowSec = A.ExtendWindowSec, @ExtendSec = A.ExtendSec,
               @ExtendCount = A.ExtendCount, @MaxExtend = A.MaxExtendCount, @BidCount = A.BidCount,
               @IsTest = I.IsTest, @BiddingPaused = A.BiddingPaused,
               @LastBidTime = A.LastBidTime, @WindowBasePrice = A.WindowBasePrice, @WindowStartTime = A.WindowStartTime
          FROM dbo.Auction A WITH (UPDLOCK, HOLDLOCK)
          JOIN dbo.Item I ON I.ItemID = A.ItemID
         WHERE A.AuctionID = @AuctionID;

        SET @now = SYSUTCDATETIME();        -- 取得鎖之後才取時間，排隊期間的時間不算

        IF @Status IS NULL                THROW 50404, N'拍賣不存在', 1;
        IF @IsTest = 1 AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @BidderID AND RoleID = 1)
                                          THROW 50403, N'測試用商品僅限管理員操作', 1;
        IF @BiddingPaused = 1             THROW 50409, N'此商品已暫停競標服務', 1;
        IF @Status <> 'Active' OR @now >= @EndTime
                                          THROW 50409, N'拍賣已結束', 1;
        IF @SellerID = @BidderID          THROW 50403, N'賣家不能對自己的商品出價', 1;

        SET @MinBid = CASE WHEN @CurrentPrice IS NULL THEN @StartPrice ELSE @CurrentPrice + @Increment END;
        IF @Amount < @MinBid
        BEGIN
            DECLARE @BasePrice int = @StartPrice,
                    @PrevBidDeltaMs bigint = NULL,
                    @PriceJumpAmount int = NULL,
                    @IsRapidJumpOutbid bit = 0,
                    @FailureID bigint = NULL,
                    @UserFailureCount int = 0;

            IF @CurrentPrice IS NOT NULL
            BEGIN
                IF @LastBidTime IS NULL
                    SELECT TOP (1) @LastBidTime = B.BidTime
                      FROM dbo.Bid B
                     WHERE B.AuctionID = @AuctionID
                     ORDER BY B.Amount DESC;

                SET @BasePrice = CASE
                    WHEN @WindowStartTime IS NOT NULL AND DATEDIFF_BIG(MILLISECOND, @WindowStartTime, @now) <= 2000 AND @WindowBasePrice IS NOT NULL
                    THEN @WindowBasePrice
                    ELSE ISNULL(@CurrentPrice, @StartPrice)
                END;

                IF @LastBidTime IS NOT NULL
                BEGIN
                    SET @PrevBidDeltaMs = DATEDIFF_BIG(MILLISECOND, @LastBidTime, @now);
                    IF @PrevBidDeltaMs < 0 SET @PrevBidDeltaMs = 0;
                END;
                SET @PriceJumpAmount = CASE WHEN @CurrentPrice > @BasePrice THEN @CurrentPrice - @BasePrice ELSE 0 END;

                IF @PrevBidDeltaMs IS NOT NULL
                   AND @PrevBidDeltaMs <= 2000
                   AND (
                         @PriceJumpAmount >= @Increment * 5
                      OR (@BasePrice > 0 AND CAST(@PriceJumpAmount AS bigint) * 5 >= @BasePrice)
                      OR (@CurrentPrice - @Amount >= @Increment * 5)
                   )
                    SET @IsRapidJumpOutbid = 1;
            END;

            IF @IsRapidJumpOutbid = 1
                SET @msg = CONCAT(
                    N'有人於 ', @PrevBidDeltaMs, N' ms 前大幅加價至 ',
                    @CurrentPrice, N' 元（跳漲 ', ISNULL(@PriceJumpAmount, 0),
                    N' 元），您的出價 ', @Amount, N' 元未達最低門檻，本次競標失敗，出價需至少 ',
                    @MinBid, N' 元'
                );
            ELSE
                SET @msg = CONCAT(
                    N'出價需至少 ', @MinBid, N' 元（目前最高 ',
                    ISNULL(@CurrentPrice, 0), N' 元，可能已被其他人超越），本次競標失敗'
                );

            INSERT dbo.BidFailureLog
                (AuctionID, BidderID, AttemptAmount, CurrentPrice, MinNextBid,
                 PrevBidDeltaMs, PriceJumpAmount, IsRapidJumpOutbid, FailReason, FailedAt, ClientIP)
            VALUES
                (@AuctionID, @BidderID, @Amount, @CurrentPrice, @MinBid,
                 @PrevBidDeltaMs, @PriceJumpAmount, @IsRapidJumpOutbid, @msg, @now, @ClientIP);
            SET @FailureID = SCOPE_IDENTITY();

            SELECT @UserFailureCount = COUNT(*)
              FROM dbo.BidFailureLog
             WHERE AuctionID = @AuctionID AND BidderID = @BidderID;

            SET @detail = CONCAT(
                N'attempt=', @Amount, N' min=', @MinBid,
                CASE WHEN @IsRapidJumpOutbid = 1
                     THEN CONCAT(N' rapid_jump delta_ms=', @PrevBidDeltaMs, N' jump=', @PriceJumpAmount)
                     ELSE N'' END
            );
            EXEC dbo.usp_WriteAudit @BidderID, 'PlaceBidFailed', 'Auction', @AuctionID, @detail, @ClientIP;
            COMMIT;

            SELECT CAST(0 AS bit)     AS Accepted,
                   @AuctionID         AS AuctionID,
                   @FailureID         AS FailureID,
                   @UserFailureCount  AS UserFailureCount,
                   @IsRapidJumpOutbid AS IsRapidJumpOutbid,
                   @PrevBidDeltaMs    AS PrevBidDeltaMs,
                   @PriceJumpAmount   AS PriceJumpAmount,
                   @Amount            AS AttemptAmount,
                   @CurrentPrice      AS CurrentPrice,
                   @MinBid            AS MinNextBid,
                   @Increment         AS BidIncrement,
                   @BidCount          AS BidCount,
                   @EndTime           AS EndTime,
                   @ExtendCount       AS ExtendCount,
                   @Status            AS Status,
                   @msg               AS Message;
            RETURN;
        END

        INSERT dbo.Bid (AuctionID, BidderID, Amount, BidTime, ClientIP)
        VALUES (@AuctionID, @BidderID, @Amount, @now, @ClientIP);
        SET @BidID = SCOPE_IDENTITY();

        SET @NewEnd = @EndTime;
        IF DATEDIFF_BIG(MILLISECOND, @now, @EndTime) <= @WindowSec * 1000 AND @ExtendCount < @MaxExtend
        BEGIN
            SET @NewEnd = DATEADD(SECOND, @ExtendSec, @now);
            IF @NewEnd > @EndTime SET @Extended = 1 ELSE SET @NewEnd = @EndTime;
        END

        DECLARE @NewWinStart datetime2(3) = CASE
            WHEN @WindowStartTime IS NULL OR DATEDIFF_BIG(MILLISECOND, @WindowStartTime, @now) > 2000
            THEN @now ELSE @WindowStartTime END;
        DECLARE @NewWinBase int = CASE
            WHEN @WindowStartTime IS NULL OR DATEDIFF_BIG(MILLISECOND, @WindowStartTime, @now) > 2000
            THEN ISNULL(@CurrentPrice, @StartPrice) ELSE ISNULL(@WindowBasePrice, @StartPrice) END;

        UPDATE dbo.Auction
           SET CurrentPrice    = @Amount,
               BidCount        = BidCount + 1,
               HighestBidID    = @BidID,
               EndTime         = @NewEnd,
               ExtendCount     = ExtendCount + @Extended,
               LastBidTime     = @now,
               WindowBasePrice = @NewWinBase,
               WindowStartTime = @NewWinStart
         WHERE AuctionID = @AuctionID;

        SET @detail = CONCAT(N'amount=', @Amount, CASE WHEN @Extended = 1 THEN N' extended' ELSE N'' END);
        EXEC dbo.usp_WriteAudit @BidderID, 'PlaceBid', 'Auction', @AuctionID, @detail, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        IF ERROR_NUMBER() IN (2601, 2627) THROW 50409, N'相同金額已有人出價，請提高金額', 1;
        THROW;
    END CATCH

    SELECT @AuctionID AS AuctionID, @BidID AS BidID, @Amount AS CurrentPrice,
           @BidCount + 1 AS BidCount, @NewEnd AS EndTime, @Extended AS Extended;
END
GO

-- 批次寫入單調閘道攔截的失敗出價紀錄與 AuditLog（Group Commit）
CREATE OR ALTER PROCEDURE dbo.sp_RecordBidFailuresBatch
    @ItemsJson nvarchar(max)
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    IF ISJSON(@ItemsJson) = 0 THROW 50400, N'批次失敗紀錄格式錯誤', 1;

    DECLARE @now datetime2(3) = SYSUTCDATETIME();
    DECLARE @batch TABLE (
        Seq               int           NOT NULL PRIMARY KEY,
        AuctionID         int           NOT NULL,
        BidderID          int           NOT NULL,
        AttemptAmount     int           NOT NULL,
        CurrentPrice      int           NULL,
        MinNextBid        int           NOT NULL,
        PrevBidDeltaMs    bigint        NULL,
        PriceJumpAmount   int           NULL,
        IsRapidJumpOutbid bit           NOT NULL,
        FailReason        nvarchar(250) NOT NULL,
        ClientIP          varchar(45)   NULL
    );
    INSERT @batch
    SELECT [seq], [aid], [mid], [attempt], [cur], [min], [delta], [jump], [rapid], [reason], [ip]
      FROM OPENJSON(@ItemsJson) WITH (
          [seq]     int           '$.seq',
          [aid]     int           '$.aid',
          [mid]     int           '$.mid',
          [attempt] int           '$.attempt',
          [cur]     int           '$.cur',
          [min]     int           '$.min',
          [delta]   bigint        '$.delta',
          [jump]    int           '$.jump',
          [rapid]   bit           '$.rapid',
          [reason]  nvarchar(250) '$.reason',
          [ip]      varchar(45)   '$.ip'
      );

    DECLARE @out TABLE (
        Seq       int    NOT NULL PRIMARY KEY,
        FailureID bigint NOT NULL,
        AuctionID int    NOT NULL,
        BidderID  int    NOT NULL
    );

    BEGIN TRY
        BEGIN TRAN;
        MERGE dbo.BidFailureLog AS tgt
        USING @batch AS src
           ON 1 = 0
         WHEN NOT MATCHED THEN
             INSERT (AuctionID, BidderID, AttemptAmount, CurrentPrice, MinNextBid,
                     PrevBidDeltaMs, PriceJumpAmount, IsRapidJumpOutbid, FailReason, FailedAt, ClientIP)
             VALUES (src.AuctionID, src.BidderID, src.AttemptAmount, src.CurrentPrice, src.MinNextBid,
                     src.PrevBidDeltaMs, src.PriceJumpAmount, src.IsRapidJumpOutbid, src.FailReason, @now, src.ClientIP)
        OUTPUT src.Seq, INSERTED.FailureID, INSERTED.AuctionID, INSERTED.BidderID
          INTO @out (Seq, FailureID, AuctionID, BidderID);

        INSERT dbo.AuditLog (MemberID, Action, TargetType, TargetID, Detail, ClientIP, CreatedAt)
        SELECT B.BidderID,
               'PlaceBidFailed',
               'Auction',
               B.AuctionID,
               CONCAT(
                   N'attempt=', B.AttemptAmount, N' min=', B.MinNextBid,
                   CASE WHEN B.IsRapidJumpOutbid = 1
                        THEN CONCAT(N' rapid_jump delta_ms=', B.PrevBidDeltaMs, N' jump=', B.PriceJumpAmount)
                        ELSE N'' END
               ),
               B.ClientIP,
               @now
          FROM @batch B;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH

    ;WITH pairs AS (
        SELECT DISTINCT AuctionID, BidderID
          FROM @out
    ), base AS (
        SELECT P.AuctionID, P.BidderID, C.TotalNow
          FROM pairs P
         CROSS APPLY (
             SELECT COUNT(*) AS TotalNow
               FROM dbo.BidFailureLog F WITH (NOLOCK)
              WHERE F.AuctionID = P.AuctionID
                AND F.BidderID  = P.BidderID
         ) C
    ), ranked AS (
        SELECT O.Seq, O.FailureID, O.AuctionID, O.BidderID,
               ROW_NUMBER() OVER (PARTITION BY O.AuctionID, O.BidderID ORDER BY O.FailureID DESC) AS RevRn
          FROM @out O
    )
    SELECT R.Seq,
           R.FailureID,
           B.TotalNow - R.RevRn + 1 AS UserFailureCount
      FROM ranked R
      JOIN base B ON B.AuctionID = R.AuctionID AND B.BidderID = R.BidderID
     ORDER BY R.Seq;
END
GO

/* =====================================================================
   4. 結標：公正、可驗證地決定得標者
      得標者 = Bid 表中金額最高者（同金額不可能發生，有 UNIQUE 保護；
      保險起見仍以 BidTime、BidID 先到者優先）
      - 無人出價或未達底價 → Unsold（流標）
      - 否則 → Sold，建立 Deal（交易紀錄），期限 3 天
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.usp_CloseAuction
    @AuctionID int, @Result varchar(10) = NULL OUTPUT
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @Status varchar(10), @EndTime datetime2(3), @Reserve int, @CurrentPrice int,
            @BiddingPaused bit,
            @WinBidID bigint, @WinnerID int, @WinAmount int,
            @now datetime2(3), @detail nvarchar(400);
    SET @Result = NULL;

    BEGIN TRY
        BEGIN TRAN;
        SELECT @Status = Status, @EndTime = EndTime, @Reserve = ReservePrice,
               @CurrentPrice = CurrentPrice, @BiddingPaused = BiddingPaused
          FROM dbo.Auction WITH (UPDLOCK, HOLDLOCK)
         WHERE AuctionID = @AuctionID;

        SET @now = SYSUTCDATETIME();        -- 取得排他鎖後才取時間，避免排隊等鎖造成逾期競態

        IF @Status = 'Active' AND @BiddingPaused = 0 AND @EndTime <= @now
        BEGIN
            SELECT TOP (1) @WinBidID = BidID, @WinnerID = BidderID, @WinAmount = Amount
              FROM dbo.Bid
             WHERE AuctionID = @AuctionID
             ORDER BY Amount DESC, BidTime ASC, BidID ASC;

            IF @WinBidID IS NULL OR (@Reserve IS NOT NULL AND @WinAmount < @Reserve)
            BEGIN
                SET @Result = 'Unsold';
                UPDATE dbo.Auction SET Status = 'Unsold', ClosedAt = @now WHERE AuctionID = @AuctionID;
                SET @detail = CASE WHEN @WinBidID IS NULL THEN N'流標：無人出價'
                                   ELSE CONCAT(N'流標：最高價 ', @WinAmount, N' 未達底價') END;
            END
            ELSE
            BEGIN
                SET @Result = 'Sold';
                UPDATE dbo.Auction
                   SET Status = 'Sold',
                       ClosedAt = @now,
                       CurrentPrice = @WinAmount,
                       HighestBidID = @WinBidID
                 WHERE AuctionID = @AuctionID;
                INSERT dbo.Deal (AuctionID, BuyerID, WinningBidID, FinalPrice, DeadlineAt)
                VALUES (@AuctionID, @WinnerID, @WinBidID, @WinAmount, DATEADD(DAY, 3, @now));
                SET @detail = CONCAT(N'得標：member=', @WinnerID, N' amount=', @WinAmount);
            END
            -- 交叉驗證：Auction.CurrentPrice 應等於 Bid 表最高價，不一致就留下紀錄
            IF ISNULL(@CurrentPrice, -1) <> ISNULL(@WinAmount, -1)
                SET @detail = CONCAT(@detail, N' [WARN CurrentPrice=', @CurrentPrice, N']');
            EXEC dbo.usp_WriteAudit NULL, 'CloseAuction', 'Auction', @AuctionID, @detail, NULL;
        END
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
END
GO

-- 對外（API / 手動）呼叫的版本：回傳結果
CREATE OR ALTER PROCEDURE dbo.sp_CloseAuction
    @AuctionID int
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @Result varchar(10);
    EXEC dbo.usp_CloseAuction @AuctionID, @Result OUTPUT;
    SELECT @AuctionID AS AuctionID, @Result AS Result;
END
GO

-- 背景排程每隔幾秒呼叫一次（SQL Express 沒有 SQL Agent，所以由 FastAPI 背景工作呼叫）
CREATE OR ALTER PROCEDURE dbo.sp_CloseExpiredAuctions
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @ids TABLE (AuctionID int PRIMARY KEY);
    DECLARE @id int, @Result varchar(10), @closed int = 0;

    INSERT @ids SELECT AuctionID FROM dbo.Auction WHERE Status = 'Active' AND BiddingPaused = 0 AND EndTime <= SYSUTCDATETIME();
    WHILE EXISTS (SELECT 1 FROM @ids)
    BEGIN
        SELECT TOP (1) @id = AuctionID FROM @ids ORDER BY AuctionID;
        EXEC dbo.usp_CloseAuction @id, @Result OUTPUT;   -- 每一場各自一個交易，互不影響
        IF @Result IS NOT NULL SET @closed += 1;
        DELETE @ids WHERE AuctionID = @id;
    END
    SELECT @closed AS ClosedCount;
END
GO

-- 賣家取消：只有「還沒有人出價」時才能取消，避免看價格不滿意就撤標
CREATE OR ALTER PROCEDURE dbo.sp_CancelAuction
    @AuctionID int, @MemberID int, @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @Status varchar(10), @SellerID int, @BidCount int, @IsTest bit;
    BEGIN TRY
        BEGIN TRAN;
        SELECT @Status = A.Status, @SellerID = I.SellerID, @BidCount = A.BidCount, @IsTest = I.IsTest
          FROM dbo.Auction A WITH (UPDLOCK, HOLDLOCK) JOIN dbo.Item I ON I.ItemID = A.ItemID
         WHERE A.AuctionID = @AuctionID;
        IF @Status IS NULL        THROW 50404, N'拍賣不存在', 1;
        IF @IsTest = 1 AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID AND RoleID = 1)
                                  THROW 50403, N'測試用商品僅限管理員檢視與操作', 1;
        IF @SellerID <> @MemberID THROW 50403, N'只有賣家可以取消拍賣', 1;
        IF @Status <> 'Active'    THROW 50409, N'拍賣已結束，無法取消', 1;
        IF @BidCount > 0          THROW 50409, N'已有人出價，不能取消（請透過檢舉管道處理）', 1;
        UPDATE dbo.Auction SET Status = 'Cancelled', ClosedAt = SYSUTCDATETIME() WHERE AuctionID = @AuctionID;
        EXEC dbo.usp_WriteAudit @MemberID, 'CancelAuction', 'Auction', @AuctionID, NULL, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
    SELECT @AuctionID AS AuctionID, 'Cancelled' AS Status;
END
GO

/* =====================================================================
   5. 留言
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_AddComment
    @AuctionID int, @MemberID int, @Content nvarchar(500), @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @CommentID bigint, @IsTest bit, @CommentCount int;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID AND Status = 'Active')
        THROW 50403, N'帳號已停權，無法留言', 1;
    SELECT @IsTest = I.IsTest
      FROM dbo.Auction A JOIN dbo.Item I ON I.ItemID = A.ItemID
     WHERE A.AuctionID = @AuctionID AND A.Status <> 'Cancelled';
    IF @IsTest IS NULL
        THROW 50404, N'拍賣不存在', 1;
    IF @IsTest = 1 AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID AND RoleID = 1)
        THROW 50403, N'測試用商品僅限管理員檢視與操作', 1;
    IF LEN(LTRIM(RTRIM(ISNULL(@Content, N'')))) = 0
        THROW 50400, N'留言內容不可空白', 1;

    BEGIN TRAN;
    INSERT dbo.AuctionComment (AuctionID, MemberID, Content) VALUES (@AuctionID, @MemberID, @Content);
    SET @CommentID = SCOPE_IDENTITY();
    UPDATE dbo.Auction
       SET CommentCount = CommentCount + 1
     WHERE AuctionID = @AuctionID;
    SELECT @CommentCount = CommentCount FROM dbo.Auction WHERE AuctionID = @AuctionID;
    EXEC dbo.usp_WriteAudit @MemberID, 'AddComment', 'Comment', @CommentID, NULL, @ClientIP;
    COMMIT;

    SELECT @CommentID AS CommentID, @CommentCount AS CommentCount;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_HideComment
    @CommentID bigint, @AdminID int, @Reason nvarchar(100)
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.AuctionComment WHERE CommentID = @CommentID)
        THROW 50404, N'留言不存在', 1;
    UPDATE dbo.AuctionComment SET IsHidden = 1, HiddenBy = @AdminID, HiddenReason = @Reason
     WHERE CommentID = @CommentID;
    EXEC dbo.usp_WriteAudit @AdminID, 'HideComment', 'Comment', @CommentID, @Reason, NULL;
    SELECT @CommentID AS CommentID, CAST(1 AS bit) AS IsHidden;
END
GO

/* =====================================================================
   6. 交易（Deal）：賣家確認完成 / 得標者棄標
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_CompleteDeal
    @DealID int, @MemberID int, @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @Status varchar(10), @SellerID int;
    BEGIN TRY
        BEGIN TRAN;
        SELECT @Status = D.Status, @SellerID = I.SellerID
          FROM dbo.Deal D WITH (UPDLOCK, HOLDLOCK)
          JOIN dbo.Auction A ON A.AuctionID = D.AuctionID
          JOIN dbo.Item I    ON I.ItemID = A.ItemID
         WHERE D.DealID = @DealID;
        IF @Status IS NULL         THROW 50404, N'交易不存在', 1;
        IF @SellerID <> @MemberID  THROW 50403, N'只有賣家可以確認交易完成', 1;
        IF @Status <> 'Pending'    THROW 50409, N'交易狀態已變更', 1;
        UPDATE dbo.Deal SET Status = 'Completed', ClosedAt = SYSUTCDATETIME() WHERE DealID = @DealID;
        EXEC dbo.usp_WriteAudit @MemberID, 'CompleteDeal', 'Deal', @DealID, NULL, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
    SELECT @DealID AS DealID, 'Completed' AS Status;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_AbandonDeal
    @DealID int, @MemberID int, @Reason nvarchar(200), @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @Status varchar(10), @BuyerID int;
    BEGIN TRY
        BEGIN TRAN;
        SELECT @Status = Status, @BuyerID = BuyerID
          FROM dbo.Deal WITH (UPDLOCK, HOLDLOCK) WHERE DealID = @DealID;
        IF @Status IS NULL        THROW 50404, N'交易不存在', 1;
        IF @BuyerID <> @MemberID  THROW 50403, N'只有得標者可以棄標', 1;
        IF @Status <> 'Pending'   THROW 50409, N'交易狀態已變更', 1;
        IF LEN(LTRIM(RTRIM(ISNULL(@Reason, N'')))) = 0 THROW 50400, N'請填寫棄標原因', 1;
        UPDATE dbo.Deal SET Status = 'Abandoned', ClosedAt = SYSUTCDATETIME(), AbandonReason = @Reason
         WHERE DealID = @DealID;
        EXEC dbo.usp_WriteAudit @MemberID, 'AbandonDeal', 'Deal', @DealID, @Reason, @ClientIP;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
    SELECT @DealID AS DealID, 'Abandoned' AS Status;
END
GO

/* =====================================================================
   7. 檢舉 / 申訴（應對管道）
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_CreateReport
    @ReporterID int, @AuctionID int, @ReportType varchar(20), @Content nvarchar(1000),
    @ClientIP varchar(45) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @DealID int, @SellerID int, @BuyerID int, @ReportID int, @IsTest bit;
    SELECT @DealID = D.DealID, @BuyerID = D.BuyerID, @SellerID = I.SellerID, @IsTest = I.IsTest
      FROM dbo.Auction A JOIN dbo.Item I ON I.ItemID = A.ItemID
      LEFT JOIN dbo.Deal D ON D.AuctionID = A.AuctionID
     WHERE A.AuctionID = @AuctionID;
    IF @SellerID IS NULL
        THROW 50404, N'拍賣不存在', 1;
    IF @IsTest = 1 AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @ReporterID AND RoleID = 1)
        THROW 50403, N'測試用商品僅限管理員檢視與操作', 1;
    -- 棄標申訴只能由交易雙方提出
    IF @ReportType = 'Abandon' AND (@DealID IS NULL OR @ReporterID NOT IN (@SellerID, @BuyerID))
        THROW 50403, N'只有交易雙方可以提出棄標申訴', 1;
    IF LEN(LTRIM(RTRIM(ISNULL(@Content, N'')))) = 0
        THROW 50400, N'請填寫內容', 1;

    INSERT dbo.Report (ReporterID, AuctionID, DealID, ReportType, Content)
    VALUES (@ReporterID, @AuctionID, @DealID, @ReportType, @Content);
    SET @ReportID = SCOPE_IDENTITY();
    EXEC dbo.usp_WriteAudit @ReporterID, 'CreateReport', 'Report', @ReportID, @ReportType, @ClientIP;
    SELECT @ReportID AS ReportID, 'Open' AS Status;
END
GO

-- 管理員處理檢舉；@MarkAbandoned = 1 時同時把交易標記為棄標（例如得標者失聯）
CREATE OR ALTER PROCEDURE dbo.sp_ResolveReport
    @ReportID int, @AdminID int, @Status varchar(10), @Resolution nvarchar(500), @MarkAbandoned bit = 0
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @Cur varchar(10), @DealID int;
    IF @Status NOT IN ('Resolved', 'Rejected') THROW 50400, N'狀態只能是 Resolved 或 Rejected', 1;
    BEGIN TRY
        BEGIN TRAN;
        SELECT @Cur = Status, @DealID = DealID FROM dbo.Report WITH (UPDLOCK, HOLDLOCK) WHERE ReportID = @ReportID;
        IF @Cur IS NULL     THROW 50404, N'檢舉不存在', 1;
        IF @Cur <> 'Open'   THROW 50409, N'檢舉已處理過', 1;
        UPDATE dbo.Report SET Status = @Status, Resolution = @Resolution, HandledBy = @AdminID,
                              HandledAt = SYSUTCDATETIME()
         WHERE ReportID = @ReportID;
        IF @MarkAbandoned = 1 AND @Status = 'Resolved' AND @DealID IS NOT NULL
            UPDATE dbo.Deal SET Status = 'Abandoned', ClosedAt = SYSUTCDATETIME(),
                                AbandonReason = CONCAT(N'[管理員判定] ', @Resolution)
             WHERE DealID = @DealID AND Status = 'Pending';
        EXEC dbo.usp_WriteAudit @AdminID, 'ResolveReport', 'Report', @ReportID, @Resolution, NULL;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
    SELECT @ReportID AS ReportID, @Status AS Status;
END
GO

/* =====================================================================
   8. 管理員：圖片審核、會員停權
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_ReviewImage
    @ImageID int, @AdminID int, @Approve bit, @Reason nvarchar(100) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.ItemImage WHERE ImageID = @ImageID) THROW 50404, N'圖片不存在', 1;
    UPDATE dbo.ItemImage
       SET ReviewStatus = CASE WHEN @Approve = 1 THEN 'Approved' ELSE 'Rejected' END,
           ReviewedBy = @AdminID, ReviewedAt = SYSUTCDATETIME(),
           RejectReason = CASE WHEN @Approve = 1 THEN NULL ELSE @Reason END
     WHERE ImageID = @ImageID;
    EXEC dbo.usp_WriteAudit @AdminID, 'ReviewImage', 'Image', @ImageID, @Reason, NULL;
    SELECT ImageID, ReviewStatus FROM dbo.ItemImage WHERE ImageID = @ImageID;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_SetMemberStatus
    @MemberID int, @AdminID int, @Status varchar(10)
AS
BEGIN
    SET NOCOUNT ON;
    IF @Status NOT IN ('Active', 'Suspended') THROW 50400, N'狀態錯誤', 1;
    IF @MemberID = @AdminID THROW 50400, N'不能變更自己的狀態', 1;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID) THROW 50404, N'會員不存在', 1;
    UPDATE dbo.Member SET Status = @Status WHERE MemberID = @MemberID;
    EXEC dbo.usp_WriteAudit @AdminID, 'SetMemberStatus', 'Member', @MemberID, @Status, NULL;
    SELECT @MemberID AS MemberID, @Status AS Status;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_SetAuctionBiddingPaused
    @AuctionID int, @AdminID int, @BiddingPaused bit, @IsTest bit = NULL
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @AdminID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'需要管理員權限', 1;
    DECLARE @ItemID int = (SELECT ItemID FROM dbo.Auction WHERE AuctionID = @AuctionID);
    IF @ItemID IS NULL
        THROW 50404, N'拍賣不存在', 1;

    UPDATE dbo.Auction SET BiddingPaused = ISNULL(@BiddingPaused, 0) WHERE AuctionID = @AuctionID;
    IF @IsTest IS NOT NULL
        UPDATE dbo.Item SET IsTest = @IsTest WHERE ItemID = @ItemID;

    DECLARE @curPaused bit, @curTest bit;
    SELECT @curPaused = A.BiddingPaused, @curTest = I.IsTest
      FROM dbo.Auction A JOIN dbo.Item I ON I.ItemID = A.ItemID
     WHERE A.AuctionID = @AuctionID;
    DECLARE @detail nvarchar(100) = CONCAT(N'paused=', @curPaused, N', is_test=', @curTest);
    EXEC dbo.usp_WriteAudit @AdminID, 'SetAuctionBiddingPaused', 'Auction', @AuctionID, @detail, NULL;
    SELECT @AuctionID AS AuctionID, @curPaused AS BiddingPaused, @curTest AS IsTest;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_SetMemberRole
    @MemberID int, @AdminID int, @RoleID tinyint
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @AdminID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'需要管理員權限', 1;
    IF @RoleID NOT IN (1, 2) THROW 50400, N'角色代號錯誤', 1;
    IF @MemberID = @AdminID THROW 50400, N'不能變更自己的角色', 1;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID) THROW 50404, N'會員不存在', 1;
    UPDATE dbo.Member SET RoleID = @RoleID WHERE MemberID = @MemberID;
    DECLARE @rdetail nvarchar(40) = CONCAT(N'role_id=', @RoleID);
    EXEC dbo.usp_WriteAudit @AdminID, 'SetMemberRole', 'Member', @MemberID, @rdetail, NULL;
    SELECT @MemberID AS MemberID, @RoleID AS RoleID;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_SetTestAuctionTiming
    @AuctionID int, @AdminID int, @MillisecondsFromNow int
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @AdminID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'需要管理員權限', 1;
    IF @MillisecondsFromNow NOT BETWEEN 100 AND 3600000
        THROW 50400, N'MillisecondsFromNow 需介於 100 到 3600000 之間', 1;

    DECLARE @IsTest bit, @Status varchar(10);
    SELECT @IsTest = I.IsTest, @Status = A.Status
      FROM dbo.Auction A JOIN dbo.Item I ON I.ItemID = A.ItemID
     WHERE A.AuctionID = @AuctionID;
    IF @IsTest IS NULL THROW 50404, N'拍賣不存在', 1;
    IF @IsTest <> 1   THROW 50403, N'僅測試用商品 (IsTest=1) 可調整測試倒數時間', 1;
    IF @Status <> 'Active' THROW 50409, N'僅進行中拍賣可調整測試倒數時間', 1;

    DECLARE @now datetime2(3) = SYSUTCDATETIME();
    DECLARE @end datetime2(3) = DATEADD(MILLISECOND, @MillisecondsFromNow, @now);
    UPDATE dbo.Auction
       SET StartTime       = DATEADD(SECOND, -60, @now),
           OriginalEndTime = @end,
           EndTime         = @end
     WHERE AuctionID = @AuctionID;

    SELECT @AuctionID AS AuctionID, @now AS ServerNowUTC, @end AS EndTime;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_VerifyPerfInvariants
    @AdminID int
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @AdminID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'需要管理員權限', 1;

    SELECT
        (SELECT COUNT(*) FROM dbo.Auction) AS TotalAuctions,
        (SELECT COUNT(*) FROM dbo.Auction WHERE Status = 'Active') AS ActiveAuctions,
        (SELECT COUNT(*) FROM dbo.Auction WHERE Status = 'Sold') AS SoldAuctions,
        (SELECT COUNT(*) FROM dbo.Auction WHERE Status = 'Unsold') AS UnsoldAuctions,
        (SELECT COUNT(*) FROM dbo.Bid) AS TotalBids,
        (SELECT COUNT(*) FROM dbo.Deal) AS TotalDeals,
        (SELECT COUNT(*) FROM dbo.AuctionComment) AS TotalComments,
        (SELECT COUNT(*) FROM dbo.BidFailureLog) AS TotalBidFailures,
        (SELECT COUNT(*) FROM dbo.BidFailureLog WHERE IsRapidJumpOutbid = 1) AS RapidJumpOutbidFailures,
        (SELECT COUNT(*) FROM dbo.Auction WHERE ExtendCount > 0) AS ExtendedAuctions,
        (SELECT ISNULL(MAX(ExtendCount), 0) FROM dbo.Auction) AS MaxExtendObserved,
        (SELECT COUNT(*)
           FROM dbo.Auction A
          WHERE A.BidCount <> (SELECT COUNT(*) FROM dbo.Bid B WHERE B.AuctionID = A.AuctionID)) AS BidCountMismatch,
        (SELECT COUNT(*)
           FROM dbo.Auction A
          WHERE A.CommentCount <> (SELECT COUNT(*) FROM dbo.AuctionComment X WHERE X.AuctionID = A.AuctionID)) AS CommentCountMismatch,
        (SELECT COUNT(*)
           FROM dbo.Auction A
          WHERE ISNULL(A.CurrentPrice, -1) <> ISNULL((SELECT MAX(B.Amount) FROM dbo.Bid B WHERE B.AuctionID = A.AuctionID), -1)) AS PriceMismatch,
        (SELECT COUNT(*)
           FROM (SELECT AuctionID, Amount FROM dbo.Bid GROUP BY AuctionID, Amount HAVING COUNT(*) > 1) d) AS DuplicateAmount,
        (SELECT COUNT(*)
           FROM dbo.Bid B
           JOIN dbo.Auction A ON A.AuctionID = B.AuctionID
          WHERE B.BidTime >= A.EndTime OR (A.ClosedAt IS NOT NULL AND B.BidTime > A.ClosedAt)) AS LateBidAfterEndOrClose,
        (SELECT COUNT(*)
           FROM dbo.Auction A
           LEFT JOIN dbo.Deal D ON D.AuctionID = A.AuctionID
           OUTER APPLY (SELECT TOP (1) BidID, BidderID, Amount
                          FROM dbo.Bid B WHERE B.AuctionID = A.AuctionID
                         ORDER BY Amount DESC, BidTime ASC, BidID ASC) hb
          WHERE A.Status = 'Sold'
            AND (D.DealID IS NULL
                 OR D.BuyerID <> hb.BidderID
                 OR D.FinalPrice <> hb.Amount
                 OR D.WinningBidID <> hb.BidID
                 OR A.HighestBidID <> hb.BidID
                 OR A.CurrentPrice <> hb.Amount)) AS SoldDealMismatch,
        (SELECT COUNT(*)
           FROM dbo.Deal D
           JOIN dbo.Auction A ON A.AuctionID = D.AuctionID
          WHERE A.Status <> 'Sold') AS DealOnNonSoldAuction,
        (SELECT COUNT(*)
           FROM dbo.Auction A
          WHERE A.BiddingPaused = 1
            AND EXISTS (
                SELECT 1 FROM dbo.AuditLog L
                 WHERE L.Action = 'SetAuctionBiddingPaused'
                   AND L.TargetID = A.AuctionID
                   AND L.Detail LIKE N'paused=1%'
            )
            AND EXISTS (
                SELECT 1 FROM dbo.Bid B
                 WHERE B.AuctionID = A.AuctionID
                   AND B.BidTime > (SELECT MAX(L2.CreatedAt) FROM dbo.AuditLog L2
                                     WHERE L2.Action = 'SetAuctionBiddingPaused'
                                       AND L2.TargetID = A.AuctionID
                                       AND L2.Detail LIKE N'paused=1%')
            )) AS BidWhilePausedViolations;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_GetAuctionDeadlineSnapshot
    @AuctionID int, @AdminID int
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @AdminID AND RoleID = 1 AND Status = 'Active')
        THROW 50403, N'需要管理員權限', 1;

    ;WITH hb AS (
        SELECT TOP (1) BidID, BidderID, Amount, BidTime
          FROM dbo.Bid
         WHERE AuctionID = @AuctionID
         ORDER BY Amount DESC, BidTime ASC, BidID ASC
    )
    SELECT A.AuctionID,
           A.Status,
           A.BiddingPaused,
           A.StartPrice,
           A.ReservePrice,
           A.CurrentPrice,
           A.BidCount,
           A.HighestBidID,
           A.ExtendWindowSec,
           A.ExtendSec,
           A.MaxExtendCount,
           A.ExtendCount,
           A.OriginalEndTime,
           A.EndTime,
           A.ClosedAt,
           hb.BidID      AS TopBidID,
           hb.BidderID   AS TopBidderID,
           hb.Amount     AS TopAmount,
           hb.BidTime    AS TopBidTime,
           D.DealID,
           D.BuyerID     AS DealBuyerID,
           D.WinningBidID AS DealWinningBidID,
           D.FinalPrice  AS DealFinalPrice,
           (SELECT COUNT(*) FROM dbo.Bid B WHERE B.AuctionID = A.AuctionID
               AND (B.BidTime >= A.EndTime OR (A.ClosedAt IS NOT NULL AND B.BidTime > A.ClosedAt))) AS LateBids,
           (SELECT COUNT(*) FROM dbo.Bid B WHERE B.AuctionID = A.AuctionID) AS ActualBidRows,
           (SELECT COUNT(*) FROM dbo.BidFailureLog F WHERE F.AuctionID = A.AuctionID) AS FailureLogCount,
           (SELECT COUNT(*) FROM dbo.BidFailureLog F WHERE F.AuctionID = A.AuctionID AND F.IsRapidJumpOutbid = 1) AS RapidJumpFailureCount
      FROM dbo.Auction A
      LEFT JOIN hb ON 1 = 1
      LEFT JOIN dbo.Deal D ON D.AuctionID = A.AuctionID
     WHERE A.AuctionID = @AuctionID;
END
GO

/* =====================================================================
   9. 我的設備
   ===================================================================== */
CREATE OR ALTER PROCEDURE dbo.sp_CreateDevice
    @MemberID int, @CategoryID int, @Name nvarchar(50), @SpecsJson nvarchar(max) = N'[]'
AS
BEGIN
    SET NOCOUNT ON; SET XACT_ABORT ON;
    DECLARE @DeviceID int;
    IF NOT EXISTS (SELECT 1 FROM dbo.Category WHERE CategoryID = @CategoryID) THROW 50400, N'分類不存在', 1;
    IF EXISTS (SELECT 1 FROM dbo.Category WHERE ParentID = @CategoryID) THROW 50400, N'請選擇最細的分類（葉節點）', 1;
    IF ISJSON(@SpecsJson) = 0 THROW 50400, N'規格格式錯誤', 1;
    IF (SELECT COUNT(*) FROM dbo.MemberDevice WHERE MemberID = @MemberID) >= 30
        THROW 50400, N'設備最多 30 台', 1;

    DECLARE @specs TABLE (SpecKey varchar(40) PRIMARY KEY, RawValue nvarchar(100));
    INSERT @specs SELECT [key], LTRIM(RTRIM([value]))
      FROM OPENJSON(@SpecsJson) WITH ([key] varchar(40) '$.key', [value] nvarchar(100) '$.value')
     WHERE NULLIF(LTRIM(RTRIM([value])), N'') IS NOT NULL;
    IF EXISTS (SELECT 1 FROM @specs s
                WHERE NOT EXISTS (SELECT 1 FROM dbo.vd_categoryspec v WHERE v.cid = @CategoryID AND v.SpecKey = s.SpecKey))
        THROW 50400, N'含有此分類不適用的規格欄位', 1;
    IF EXISTS (SELECT 1
                 FROM @specs s
                 JOIN dbo.SpecDefinition d ON d.SpecKey = s.SpecKey
                OUTER APPLY dbo.fn_ParseSpecNumber(s.SpecKey, s.RawValue) p
                WHERE d.DataType = 'number' AND p.ParsedNum IS NULL)
        THROW 50400, N'數值規格請填數字', 1;

    BEGIN TRY
        BEGIN TRAN;
        INSERT dbo.MemberDevice (MemberID, CategoryID, Name) VALUES (@MemberID, @CategoryID, @Name);
        SET @DeviceID = SCOPE_IDENTITY();
        INSERT dbo.DeviceSpec (DeviceID, SpecKey, ValueText, ValueNum)
        SELECT @DeviceID, s.SpecKey,
               CASE WHEN d.DataType = 'text'   THEN c.CanonicalValue END,
               CASE WHEN d.DataType = 'number' THEN p.ParsedNum END
          FROM @specs s
          JOIN dbo.SpecDefinition d ON d.SpecKey = s.SpecKey
         OUTER APPLY dbo.fn_CanonicalizeSpecText(s.SpecKey, s.RawValue) c
         OUTER APPLY dbo.fn_ParseSpecNumber(s.SpecKey, s.RawValue) p;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK;
        THROW;
    END CATCH
    SELECT @DeviceID AS DeviceID;
END
GO

CREATE OR ALTER PROCEDURE dbo.sp_DeleteDevice
    @DeviceID int, @MemberID int
AS
BEGIN
    SET NOCOUNT ON;
    DELETE dbo.MemberDevice WHERE DeviceID = @DeviceID AND MemberID = @MemberID;   -- 只能刪自己的
    IF @@ROWCOUNT = 0 THROW 50404, N'設備不存在', 1;
    SELECT @DeviceID AS DeviceID;
END
GO

/* =====================================================================
   10. 器材相容性檢查（AI 建議的功能）
       - fn_CheckCompatibility：已儲存設備比對（支援大小寫/空白/多語系容錯與板型包含關係）
       - sp_CheckCompatibilityCustom：自訂／自由輸入智慧檢查（關鍵字偵測、單位換算、數值容錯）
   ===================================================================== */
CREATE OR ALTER FUNCTION dbo.fn_CheckCompatibility (@ItemID int, @DeviceID int)
RETURNS TABLE
AS
RETURN
WITH ctx AS (
    SELECT I.ItemID, IC.IDPath AS ItemPath, D.DeviceID, DC.IDPath AS DevicePath
      FROM dbo.Item I
      JOIN dbo.Category IC ON IC.CategoryID = I.CategoryID
      CROSS JOIN dbo.MemberDevice D
      JOIN dbo.Category DC ON DC.CategoryID = D.CategoryID
     WHERE I.ItemID = @ItemID AND D.DeviceID = @DeviceID
), r AS (
    SELECT R.RuleID, R.Description, R.Operator, SI.DataType,
           R.ItemSpecKey, R.DeviceSpecKey,
           SI.Name AS ItemSpecName, SDV.Name AS DeviceSpecName, SI.Unit,
           CASE WHEN R.ItemSpecKey   = 'pcie_slot' THEN COALESCE(C1.CanonicalValue, N'PCIe x16') ELSE C1.CanonicalValue END AS ItemText,
           CASE WHEN R.ItemSpecKey   = 'pcie_slot' THEN COALESCE(C1.NormValue,      N'PCIEX16')  ELSE C1.NormValue      END AS ItemNorm,
           S1.ValueNum AS ItemNum,
           CASE WHEN R.DeviceSpecKey = 'pcie_slot' THEN COALESCE(C2.CanonicalValue, N'PCIe x16') ELSE C2.CanonicalValue END AS DeviceText,
           CASE WHEN R.DeviceSpecKey = 'pcie_slot' THEN COALESCE(C2.NormValue,      N'PCIEX16')  ELSE C2.NormValue      END AS DeviceNorm,
           S2.ValueNum AS DeviceNum,
           COALESCE(C2.MatchNote, C1.MatchNote) AS MatchNote
      FROM ctx
      CROSS JOIN dbo.CompatibilityRule R
      JOIN dbo.Category RIC ON RIC.CategoryID = R.ItemCategoryID   AND ctx.ItemPath   LIKE RIC.IDPath + '%'
      JOIN dbo.Category RDC ON RDC.CategoryID = R.DeviceCategoryID AND ctx.DevicePath LIKE RDC.IDPath + '%'
      JOIN dbo.SpecDefinition SI  ON SI.SpecKey  = R.ItemSpecKey
      JOIN dbo.SpecDefinition SDV ON SDV.SpecKey = R.DeviceSpecKey
      LEFT JOIN dbo.ItemSpec   S1 ON S1.ItemID   = ctx.ItemID   AND S1.SpecKey = R.ItemSpecKey
      LEFT JOIN dbo.DeviceSpec S2 ON S2.DeviceID = ctx.DeviceID AND S2.SpecKey = R.DeviceSpecKey
     OUTER APPLY dbo.fn_CanonicalizeSpecText(R.ItemSpecKey, S1.ValueText) C1
     OUTER APPLY dbo.fn_CanonicalizeSpecText(R.DeviceSpecKey, S2.ValueText) C2
), v AS (
    SELECT r.*,
           COALESCE(ItemText,   CONVERT(nvarchar(30), CAST(ItemNum AS float)))   AS ItemValue,
           COALESCE(DeviceText, CONVERT(nvarchar(30), CAST(DeviceNum AS float))) AS DeviceValue,
           CASE
             WHEN DataType = 'text'   AND (ItemText IS NULL OR DeviceText IS NULL) THEN N'資料不足'
             WHEN DataType = 'number' AND (ItemNum  IS NULL OR DeviceNum  IS NULL) THEN N'資料不足'
             WHEN DataType = 'text' AND ItemSpecKey = 'mb_form_factor' AND DeviceSpecKey = 'case_form_factor'
                  AND (
                        (ItemNorm = N'ATX'  AND DeviceNorm = N'ATX')
                     OR (ItemNorm = N'MATX' AND DeviceNorm IN (N'ATX', N'MATX'))
                     OR (ItemNorm = N'ITX'  AND DeviceNorm IN (N'ATX', N'MATX', N'ITX'))
                  ) THEN N'相容'
             WHEN DataType = 'text' AND ItemSpecKey = 'case_form_factor' AND DeviceSpecKey = 'mb_form_factor'
                  AND (
                        (ItemNorm = N'ATX'  AND DeviceNorm IN (N'ATX', N'MATX', N'ITX'))
                     OR (ItemNorm = N'MATX' AND DeviceNorm IN (N'MATX', N'ITX'))
                     OR (ItemNorm = N'ITX'  AND DeviceNorm = N'ITX')
                  ) THEN N'相容'
             WHEN DataType = 'text'   AND Operator = '='
                  AND ItemNorm COLLATE Chinese_Taiwan_Stroke_CI_AI = DeviceNorm COLLATE Chinese_Taiwan_Stroke_CI_AI
                  THEN N'相容'
             WHEN DataType = 'number' AND ((Operator = '='  AND ItemNum =  DeviceNum)
                                        OR (Operator = '<=' AND ItemNum <= DeviceNum)
                                        OR (Operator = '>=' AND ItemNum >= DeviceNum)) THEN N'相容'
             ELSE N'不相容'
           END AS Result
      FROM r
)
SELECT RuleID, Description, Operator, ItemSpecName, DeviceSpecName, Unit, ItemValue, DeviceValue, MatchNote, Result,
       CASE Result
         WHEN N'資料不足' THEN CONCAT(N'缺少',
                                CASE WHEN ItemValue IS NULL THEN CONCAT(N'商品的「', ItemSpecName, N'」') ELSE N'' END,
                                CASE WHEN ItemValue IS NULL AND DeviceValue IS NULL THEN N'與' ELSE N'' END,
                                CASE WHEN DeviceValue IS NULL THEN CONCAT(N'設備的「', DeviceSpecName, N'」') ELSE N'' END,
                                N'，無法判斷')
         ELSE CONCAT(Description, N'：商品 ', ItemSpecName, N' = ', ItemValue, ISNULL(Unit, N''),
                     N'，設備 ', DeviceSpecName, N' = ', DeviceValue, ISNULL(Unit, N''))
       END AS Reason
  FROM v;
GO

-- API 呼叫入口：先確認設備是「自己的」（防 BOLA），再回傳逐條結果
CREATE OR ALTER PROCEDURE dbo.sp_CheckCompatibility
    @AuctionID int, @DeviceID int, @MemberID int
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @ItemID int, @IsTest bit;
    SELECT @ItemID = A.ItemID, @IsTest = I.IsTest
      FROM dbo.Auction A JOIN dbo.Item I ON I.ItemID = A.ItemID
     WHERE A.AuctionID = @AuctionID;
    IF @ItemID IS NULL THROW 50404, N'拍賣不存在', 1;
    IF @IsTest = 1 AND NOT EXISTS (SELECT 1 FROM dbo.Member WHERE MemberID = @MemberID AND RoleID = 1)
        THROW 50403, N'測試用商品僅限管理員檢視與操作', 1;
    IF NOT EXISTS (SELECT 1 FROM dbo.MemberDevice WHERE DeviceID = @DeviceID AND MemberID = @MemberID)
        THROW 50404, N'設備不存在', 1;     -- 回 404 而不是 403：不透露別人的設備是否存在
    SELECT RuleID, Description, Operator, ItemSpecName, DeviceSpecName, Unit,
           ItemValue, DeviceValue, MatchNote, Result, Reason
      FROM dbo.fn_CheckCompatibility(@ItemID, @DeviceID)
     ORDER BY RuleID;
END
GO

-- 自訂／自由輸入相容性檢查：不需登入或先建設備，直接輸入文字、型號關鍵字或規格值
CREATE OR ALTER PROCEDURE dbo.sp_CheckCompatibilityCustom
    @AuctionID        int,
    @DeviceCategoryID int            = 0,
    @FreeText         nvarchar(1000) = N'',
    @SpecsJson        nvarchar(max)  = N'[]',
    @TolerancePct     decimal(5,2)   = 0,
    @IsAdmin          bit            = 0
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @ItemID int, @ItemCategoryID int, @ItemCatPath varchar(100), @DeviceCatPath varchar(100) = NULL, @IsTest bit = 0;

    SELECT @ItemID = I.ItemID, @ItemCategoryID = I.CategoryID, @ItemCatPath = C.IDPath, @IsTest = I.IsTest
      FROM dbo.Auction A
      JOIN dbo.Item I     ON I.ItemID = A.ItemID
      JOIN dbo.Category C ON C.CategoryID = I.CategoryID
     WHERE A.AuctionID = @AuctionID;
    IF @ItemID IS NULL
        THROW 50404, N'拍賣不存在', 1;
    IF @IsTest = 1 AND ISNULL(@IsAdmin, 0) = 0
        THROW 50403, N'測試用商品僅限管理員檢視與操作', 1;

    IF @TolerancePct IS NULL OR @TolerancePct < 0 OR @TolerancePct > 20
        THROW 50400, N'數值容錯比例需介於 0% 到 20% 之間', 1;

    SET @SpecsJson = COALESCE(NULLIF(LTRIM(RTRIM(@SpecsJson)), N''), N'[]');
    IF ISJSON(@SpecsJson) = 0
        THROW 50400, N'規格格式錯誤', 1;

    IF ISNULL(@DeviceCategoryID, 0) > 0
    BEGIN
        SELECT @DeviceCatPath = IDPath FROM dbo.Category WHERE CategoryID = @DeviceCategoryID;
        IF @DeviceCatPath IS NULL
            THROW 50400, N'設備分類不存在', 1;
    END

    /* ---- 1. 整理此拍賣適用的所有規則 ---- */
    DECLARE @rules TABLE
    (
        RuleID             int           NOT NULL,
        ItemCategoryID     int           NOT NULL,
        DeviceCategoryID   int           NOT NULL,
        DeviceCategoryName nvarchar(50)  NOT NULL,
        ItemSpecKey        varchar(40)   NOT NULL,
        DeviceSpecKey      varchar(40)   NOT NULL,
        Operator           varchar(2)    NOT NULL,
        Description        nvarchar(200) NOT NULL,
        DataType           varchar(10)   NOT NULL,
        ItemSpecName       nvarchar(50)  NOT NULL,
        DeviceSpecName     nvarchar(50)  NOT NULL,
        Unit               nvarchar(10)  NULL,
        ItemText           nvarchar(100) NULL,
        ItemNorm           nvarchar(100) NULL,
        ItemNum            decimal(10,2) NULL
    );

    INSERT @rules
    SELECT R.RuleID, R.ItemCategoryID, R.DeviceCategoryID, DC.Name,
           R.ItemSpecKey, R.DeviceSpecKey, R.Operator, R.Description,
           SI.DataType, SI.Name, SDV.Name, SI.Unit,
           CASE WHEN R.ItemSpecKey = 'pcie_slot' THEN COALESCE(S1.ValueText, N'PCIe x16') ELSE S1.ValueText END,
           CASE WHEN R.ItemSpecKey = 'pcie_slot' THEN COALESCE(dbo.fn_NormalizeSpecToken(S1.ValueText), N'PCIEX16') ELSE dbo.fn_NormalizeSpecToken(S1.ValueText) END,
           S1.ValueNum
      FROM dbo.CompatibilityRule R
      JOIN dbo.Category RIC        ON RIC.CategoryID = R.ItemCategoryID   AND @ItemCatPath LIKE RIC.IDPath + '%'
      JOIN dbo.Category DC         ON DC.CategoryID  = R.DeviceCategoryID
      JOIN dbo.SpecDefinition SI   ON SI.SpecKey     = R.ItemSpecKey
      JOIN dbo.SpecDefinition SDV  ON SDV.SpecKey    = R.DeviceSpecKey
      LEFT JOIN dbo.ItemSpec S1    ON S1.ItemID      = @ItemID AND S1.SpecKey = R.ItemSpecKey
     WHERE (@DeviceCatPath IS NULL OR @DeviceCatPath LIKE DC.IDPath + '%');

    /* ---- 2. 建立使用者本次輸入的規格集合 ---- */
    DECLARE @userSpecs TABLE
    (
        SpecKey   varchar(40)   PRIMARY KEY,
        RawInput  nvarchar(100) NULL,
        ValueText nvarchar(100) NULL,
        NormValue nvarchar(100) NULL,
        ValueNum  decimal(10,2) NULL,
        MatchNote nvarchar(300) NULL
    );

    -- 2A. 結構化欄位輸入（含空白/大小寫/全形/多語系容錯 + 單位換算）
    DECLARE @rawSpecs TABLE (SpecKey varchar(40) PRIMARY KEY, RawValue nvarchar(100));
    IF @SpecsJson <> N'[]'
    BEGIN
        INSERT @rawSpecs (SpecKey, RawValue)
        SELECT [key], LTRIM(RTRIM([value]))
          FROM OPENJSON(@SpecsJson) WITH ([key] varchar(40) '$.key', [value] nvarchar(100) '$.value')
         WHERE NULLIF(LTRIM(RTRIM([value])), N'') IS NOT NULL;

        IF EXISTS (SELECT 1
                     FROM @rawSpecs rs
                     JOIN dbo.SpecDefinition d ON d.SpecKey = rs.SpecKey
                    OUTER APPLY dbo.fn_ParseSpecNumber(rs.SpecKey, rs.RawValue) p
                    WHERE d.DataType = 'number' AND p.ParsedNum IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM dbo.SpecSynonym S
                           WHERE S.SpecKey = rs.SpecKey
                             AND S.MatchType = N'顯卡僅提示'
                             AND (
                                   S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_CompactSpecToken(rs.RawValue) COLLATE Chinese_Taiwan_Stroke_CI_AI
                                OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_NormalizeSpecToken(rs.RawValue) COLLATE Chinese_Taiwan_Stroke_CI_AI
                             )
                      ))
            THROW 50400, N'數值規格請填數字（可含單位如 mm、cm、W、kW、Ω）', 1;

        INSERT @userSpecs (SpecKey, RawInput, ValueText, NormValue, ValueNum, MatchNote)
        SELECT rs.SpecKey,
               rs.RawValue,
               CASE WHEN d.DataType = 'text'   THEN c.CanonicalValue END,
               CASE WHEN d.DataType = 'text'   THEN c.NormValue END,
               CASE WHEN d.DataType = 'number' THEN p.ParsedNum END,
               CASE
                 WHEN d.DataType = 'text' THEN COALESCE(
                     c.MatchNote,
                     CASE WHEN c.NormValue IS NOT NULL AND c.NormValue COLLATE Latin1_General_BIN2 <> rs.RawValue COLLATE Latin1_General_BIN2
                          THEN CONCAT(N'格式容錯「', rs.RawValue, N'」→「', c.NormValue, N'」')
                     END)
                 WHEN p.ParsedNum IS NULL AND gh.CanonicalValue IS NOT NULL THEN
                     CONCAT(N'⚠️ 偵測到顯卡簡稱「', rs.RawValue, N'」：', gh.CanonicalValue, N'，因各廠牌非公版差異大，不直接帶入相符，請輸入實際數值')
                 ELSE COALESCE(
                     p.UnitNote,
                     CASE WHEN CONVERT(nvarchar(30), CAST(p.ParsedNum AS float)) COLLATE Latin1_General_BIN2 <> rs.RawValue COLLATE Latin1_General_BIN2
                          THEN CONCAT(N'數值擷取「', rs.RawValue, N'」→「', CONVERT(nvarchar(30), CAST(p.ParsedNum AS float)), N'」')
                     END)
               END
          FROM @rawSpecs rs
          JOIN dbo.SpecDefinition d ON d.SpecKey = rs.SpecKey
         OUTER APPLY dbo.fn_CanonicalizeSpecText(rs.SpecKey, rs.RawValue) c
         OUTER APPLY dbo.fn_ParseSpecNumber(rs.SpecKey, rs.RawValue) p
         OUTER APPLY (
             SELECT TOP (1) S.CanonicalValue
               FROM dbo.SpecSynonym S
              WHERE S.SpecKey = rs.SpecKey
                AND S.MatchType = N'顯卡僅提示'
                AND (
                      S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_CompactSpecToken(rs.RawValue) COLLATE Chinese_Taiwan_Stroke_CI_AI
                   OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_NormalizeSpecToken(rs.RawValue) COLLATE Chinese_Taiwan_Stroke_CI_AI
                )
              ORDER BY LEN(S.NormKeyword) DESC, S.SynonymID ASC
         ) gh;
    END

    -- 2B. 自由文字輸入（先擷取帶單位數值，再偵測常見簡稱、型號關鍵字與多語系同義詞）
    DECLARE @otherHint nvarchar(200) = NULL;
    DECLARE @hintedCats TABLE
    (
        CategoryID    int           PRIMARY KEY,
        SampleKeyword nvarchar(100) NULL,
        SampleCanon   nvarchar(200) NULL
    );
    IF LEN(LTRIM(RTRIM(ISNULL(@FreeText, N'')))) > 0
    BEGIN
        DECLARE @cleanFree   nvarchar(1000) = TRANSLATE(@FreeText, N'，,。；;、：:()（）/｜|', N'               ');
        DECLARE @compactFree nvarchar(1000) = dbo.fn_CompactSpecToken(@FreeText);
        DECLARE @normFree    nvarchar(1000) = dbo.fn_NormalizeSpecToken(@FreeText);

        DECLARE @rawTok TABLE (Ord int NOT NULL, Tok nvarchar(100) NOT NULL);
        INSERT @rawTok (Ord, Tok)
        SELECT ROW_NUMBER() OVER (ORDER BY ordinal), LTRIM(RTRIM(value))
          FROM STRING_SPLIT(@cleanFree, N' ', 1)
         WHERE LEN(LTRIM(RTRIM(value))) > 0;

        DECLARE @tokens TABLE
        (
            Ord        int           PRIMARY KEY,
            Tok        nvarchar(100) NOT NULL,
            NormTok    nvarchar(100) NULL,
            CompactTok nvarchar(100) NULL,
            NextTok    nvarchar(100) NULL
        );
        INSERT @tokens (Ord, Tok, NormTok, CompactTok, NextTok)
        SELECT Ord,
               Tok,
               dbo.fn_NormalizeSpecToken(Tok),
               dbo.fn_CompactSpecToken(Tok),
               LEAD(Tok) OVER (ORDER BY Ord)
          FROM @rawTok;

        -- (i) 自由文字數值與單位自動擷取（如「33.5 公分」、「0.75kW」、「300 歐姆」）
        ;WITH numCand AS (
            SELECT Ord,
                   Tok,
                   PATINDEX(N'%[0-9]%' COLLATE Latin1_General_BIN2, Tok) AS dpos,
                   CASE
                     WHEN RIGHT(Tok, 1) COLLATE Latin1_General_BIN2 LIKE N'[0-9]'
                          AND NextTok IS NOT NULL
                          AND LEFT(NextTok, 1) COLLATE Latin1_General_BIN2 NOT LIKE N'[0-9]'
                     THEN Tok + NextTok
                     ELSE Tok
                   END AS Snippet
              FROM @tokens
             WHERE PATINDEX(N'%[0-9]%' COLLATE Latin1_General_BIN2, Tok) > 0
        ), numGuard AS (
            SELECT Ord, Snippet,
                   SUBSTRING(Snippet, dpos, 50) AS Tail
              FROM numCand
             WHERE dpos = 1
                OR SUBSTRING(Tok, dpos - 1, 1) COLLATE Latin1_General_BIN2 NOT LIKE N'[A-Za-z-]'
        ), numParts AS (
            SELECT Ord, Tail,
                   PATINDEX(N'%[^0-9.]%' COLLATE Latin1_General_BIN2, Tail + N' ') AS sep_pos
              FROM numGuard
        ), numClassified AS (
            SELECT Ord, Tail,
                   UPPER(LTRIM(SUBSTRING(Tail, sep_pos, 20)) COLLATE Chinese_Taiwan_Stroke_CI_AI) AS UnitStr
              FROM numParts
             WHERE sep_pos > 1
        ), numWithKind AS (
            SELECT Ord, Tail,
                   CASE
                     WHEN UnitStr LIKE N'CM%' OR UnitStr LIKE N'MM%' OR UnitStr LIKE N'公分%'
                          OR UnitStr LIKE N'厘米%' OR UnitStr LIKE N'公釐%' OR UnitStr LIKE N'毫米%'
                          THEN 'length'
                     WHEN UnitStr LIKE N'KW%' OR UnitStr LIKE N'千瓦%' OR UnitStr LIKE N'瓦%'
                          OR UnitStr = N'W'
                          OR (LEFT(UnitStr, 1) = N'W' AND UNICODE(SUBSTRING(UnitStr, 2, 1)) > 127)
                          THEN 'power'
                     WHEN UnitStr LIKE N'OHM%' OR UnitStr LIKE N'Ω%' OR UnitStr LIKE N'歐%'
                          THEN 'ohm'
                     WHEN UnitStr LIKE N'TB%' OR UnitStr LIKE N'GB%'
                          THEN 'capacity'
                     WHEN UnitStr LIKE N'KG%' OR UnitStr LIKE N'公斤%' OR UnitStr LIKE N'公克%'
                          THEN 'weight'
                     ELSE NULL
                   END AS UnitKind
              FROM numClassified
        ), targetNumKeys AS (
            SELECT DISTINCT DeviceSpecKey AS SpecKey,
                   CASE
                     WHEN DeviceSpecKey IN ('gpu_length_mm', 'case_max_gpu_length_mm') THEN 'length'
                     WHEN DeviceSpecKey IN ('psu_watt', 'gpu_recommended_psu_w', 'cpu_tdp_w') THEN 'power'
                     WHEN DeviceSpecKey IN ('headphone_impedance_ohm', 'amp_max_impedance_ohm',
                                            'speaker_impedance_ohm', 'amp_min_speaker_impedance_ohm') THEN 'ohm'
                     WHEN DeviceSpecKey = 'ram_capacity_gb' THEN 'capacity'
                     WHEN DeviceSpecKey = 'tripod_load_kg'  THEN 'weight'
                     ELSE NULL
                   END AS ExpectedKind
              FROM @rules
             WHERE DataType = 'number'
               AND DeviceSpecKey NOT IN (SELECT SpecKey FROM @userSpecs)
        ), matchedNum AS (
            SELECT t.SpecKey,
                   n.Tail AS Snippet,
                   p.ParsedNum,
                   p.UnitNote,
                   ROW_NUMBER() OVER (PARTITION BY t.SpecKey ORDER BY n.Ord ASC) AS rn
              FROM targetNumKeys t
              JOIN numWithKind n ON n.UnitKind = t.ExpectedKind
             OUTER APPLY dbo.fn_ParseSpecNumber(t.SpecKey, n.Tail) p
             WHERE p.ParsedNum IS NOT NULL
        )
        INSERT @userSpecs (SpecKey, RawInput, ValueText, NormValue, ValueNum, MatchNote)
        SELECT SpecKey,
               Snippet,
               NULL,
               NULL,
               ParsedNum,
               CONCAT(N'文字偵測數值「', Snippet, N'」',
                      CASE WHEN UnitNote IS NOT NULL THEN CONCAT(N'（', UnitNote, N'）') ELSE N'' END)
          FROM matchedNum
         WHERE rn = 1;

        -- (ii) 文字與數值簡稱／型號關鍵字／多語系同義詞偵測（單次掃描 SpecSynonym 物化至 @allSynHits）
        DECLARE @allSynHits TABLE
        (
            SynonymID      int           NOT NULL,
            SpecKey        varchar(40)   NOT NULL,
            CanonicalValue nvarchar(100) NOT NULL,
            Keyword        nvarchar(100) NOT NULL,
            NormKeyword    nvarchar(100) NOT NULL,
            CategoryHintID int           NULL,
            MatchType      nvarchar(20)  NOT NULL,
            MatchBranch    tinyint       NOT NULL
        );

        INSERT @allSynHits
            (SynonymID, SpecKey, CanonicalValue, Keyword, NormKeyword, CategoryHintID, MatchType, MatchBranch)
        SELECT S.SynonymID, S.SpecKey, S.CanonicalValue, S.Keyword, S.NormKeyword, S.CategoryHintID, S.MatchType,
               CASE
                 WHEN (
                        (
                          LEN(S.NormKeyword) >= 3
                          AND PATINDEX(N'%[^0-9]%' COLLATE Latin1_General_BIN2, S.NormKeyword) > 0
                          AND S.NormKeyword COLLATE Latin1_General_BIN2 NOT LIKE N'R[3579][0-9][0-9][0-9]%'
                          AND S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI NOT IN (N'7600X', N'7700X', N'7900X')
                        )
                        OR UNICODE(LEFT(S.NormKeyword, 1)) > 127
                        OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI IN (N'D4', N'D5')
                      )
                      AND (
                           @normFree    COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                        OR @compactFree COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                      ) THEN 1
                 WHEN (
                        (LEN(S.NormKeyword) = 2 AND UNICODE(LEFT(S.NormKeyword, 1)) <= 127)
                        OR PATINDEX(N'%[^0-9]%' COLLATE Latin1_General_BIN2, S.NormKeyword) = 0
                        OR S.NormKeyword COLLATE Latin1_General_BIN2 LIKE N'R[3579][0-9][0-9][0-9]%'
                        OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI IN (N'7600X', N'7700X', N'7900X')
                      )
                      AND EXISTS (
                          SELECT 1 FROM @tokens T
                           WHERE T.NormTok COLLATE Chinese_Taiwan_Stroke_CI_AI = S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI
                              OR T.CompactTok COLLATE Chinese_Taiwan_Stroke_CI_AI = S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI
                      ) THEN 2
                 ELSE 3
               END AS MatchBranch
          FROM dbo.SpecSynonym S
         WHERE (
                 (
                   (
                     LEN(S.NormKeyword) >= 3
                     AND PATINDEX(N'%[^0-9]%' COLLATE Latin1_General_BIN2, S.NormKeyword) > 0
                     AND S.NormKeyword COLLATE Latin1_General_BIN2 NOT LIKE N'R[3579][0-9][0-9][0-9]%'
                     AND S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI NOT IN (N'7600X', N'7700X', N'7900X')
                   )
                   OR UNICODE(LEFT(S.NormKeyword, 1)) > 127
                   OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI IN (N'D4', N'D5')
                 )
                 AND (
                      @normFree    COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                   OR @compactFree COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                 )
               )
            OR (
                 (
                   (LEN(S.NormKeyword) = 2 AND UNICODE(LEFT(S.NormKeyword, 1)) <= 127)
                   OR PATINDEX(N'%[^0-9]%' COLLATE Latin1_General_BIN2, S.NormKeyword) = 0
                   OR S.NormKeyword COLLATE Latin1_General_BIN2 LIKE N'R[3579][0-9][0-9][0-9]%'
                   OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI IN (N'7600X', N'7700X', N'7900X')
                 )
                 AND EXISTS (
                     SELECT 1 FROM @tokens T
                      WHERE T.NormTok COLLATE Chinese_Taiwan_Stroke_CI_AI = S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI
                         OR T.CompactTok COLLATE Chinese_Taiwan_Stroke_CI_AI = S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI
                 )
               )
            OR (
                 LEN(S.NormKeyword) = 1
                 AND @normFree COLLATE Chinese_Taiwan_Stroke_CI_AI = S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI
               );

        ;WITH targetSynKeys AS (
            SELECT DISTINCT DeviceSpecKey AS SpecKey, DataType
              FROM @rules
             WHERE DeviceSpecKey NOT IN (SELECT SpecKey FROM @userSpecs)
        ), matchedSyn AS (
            SELECT k.SpecKey,
                   k.DataType,
                   S.Keyword,
                   S.CanonicalValue,
                   dbo.fn_NormalizeSpecToken(S.CanonicalValue) AS NormVal,
                   TRY_CONVERT(decimal(10,2), S.CanonicalValue) AS NumVal,
                   S.MatchType,
                   ROW_NUMBER() OVER (
                       PARTITION BY k.SpecKey
                       ORDER BY CASE WHEN S.MatchType = N'晶片組推論' THEN 1 ELSE 0 END ASC,
                                LEN(S.NormKeyword) DESC, S.SynonymID ASC
                   ) AS rn
              FROM targetSynKeys k
              JOIN @allSynHits S ON S.SpecKey = k.SpecKey
        )
        INSERT @userSpecs (SpecKey, RawInput, ValueText, NormValue, ValueNum, MatchNote)
        SELECT SpecKey,
               Keyword,
               CASE WHEN DataType = 'text' AND MatchType <> N'顯卡僅提示' THEN CanonicalValue END,
               CASE WHEN DataType = 'text' AND MatchType <> N'顯卡僅提示' THEN NormVal END,
               CASE WHEN DataType = 'number' AND MatchType <> N'顯卡僅提示' THEN NumVal END,
               CASE
                 WHEN MatchType = N'顯卡僅提示'
                      THEN CONCAT(N'⚠️ 偵測到顯卡簡稱「', Keyword, N'」：', CanonicalValue, N'，因各廠牌非公版差異大，不直接帶入相符，請輸入實際數值')
                 ELSE CONCAT(MatchType, N'偵測關鍵字「', Keyword, N'」→「', CanonicalValue, N'」')
               END
          FROM matchedSyn
         WHERE rn = 1
           AND (DataType = 'text' OR NumVal IS NOT NULL OR MatchType = N'顯卡僅提示');

        -- (ii-b) 辨識輸入文字所指涉的設備品類（用於 PCIe x16 雙向判定與「無適用規則」過濾）
        ;WITH synCatCand AS (
            SELECT S.CategoryHintID AS CategoryID,
                   S.Keyword,
                   S.CanonicalValue,
                   ROW_NUMBER() OVER (
                       PARTITION BY S.CategoryHintID
                       ORDER BY CASE WHEN S.MatchType = N'顯卡僅提示' THEN 0 ELSE 1 END ASC,
                                LEN(S.NormKeyword) DESC, S.SynonymID ASC
                   ) AS rn
              FROM @allSynHits S
             WHERE S.CategoryHintID IS NOT NULL
        )
        INSERT @hintedCats (CategoryID, SampleKeyword, SampleCanon)
        SELECT CategoryID, Keyword, CanonicalValue
          FROM synCatCand
         WHERE rn = 1;

        ;WITH explicitCatKw AS (
            SELECT v.CategoryID, v.Keyword
              FROM (VALUES
                (11, N'CPU'), (11, N'處理器'),
                (12, N'主機板'), (12, N'板子'),
                (13, N'記憶體'), (13, N'RAM'),
                (14, N'顯示卡'), (14, N'顯卡'), (14, N'GPU'),
                (15, N'電源供應器'), (15, N'電供'), (15, N'電源'), (15, N'PSU'),
                (16, N'機殼'), (16, N'CASE'),
                (17, N'儲存裝置'), (17, N'硬碟'), (17, N'SSD'), (17, N'NVME'), (17, N'M2'),
                (21, N'耳機'), (22, N'耳擴'), (22, N'DAC'), (23, N'喇叭'), (24, N'擴大機'),
                (31, N'相機機身'), (31, N'機身'), (31, N'相機'),
                (32, N'鏡頭'), (33, N'閃光燈'), (33, N'閃燈'), (34, N'腳架')
              ) AS v(CategoryID, Keyword)
             WHERE (
                     UNICODE(LEFT(v.Keyword, 1)) > 127
                     AND @FreeText COLLATE Chinese_Taiwan_Stroke_CI_AI LIKE N'%' + v.Keyword COLLATE Chinese_Taiwan_Stroke_CI_AI + N'%'
                   )
                OR (
                     UNICODE(LEFT(v.Keyword, 1)) <= 127
                     AND EXISTS (
                         SELECT 1 FROM @tokens T
                          WHERE T.NormTok COLLATE Chinese_Taiwan_Stroke_CI_AI = v.Keyword COLLATE Chinese_Taiwan_Stroke_CI_AI
                     )
                   )
        ), dedupCatKw AS (
            SELECT CategoryID, Keyword,
                   ROW_NUMBER() OVER (PARTITION BY CategoryID ORDER BY LEN(Keyword) DESC) AS rn
              FROM explicitCatKw
        )
        INSERT @hintedCats (CategoryID, SampleKeyword, SampleCanon)
        SELECT d.CategoryID, d.Keyword, NULL
          FROM dedupCatKw d
         WHERE d.rn = 1
           AND NOT EXISTS (SELECT 1 FROM @hintedCats h WHERE h.CategoryID = d.CategoryID);

        -- (iii) 若輸入未能配對本商品任何適用規則，偵測跨品類簡稱以便給予友善提示
        IF NOT EXISTS (SELECT 1 FROM @rules R JOIN @userSpecs U ON U.SpecKey = R.DeviceSpecKey)
        BEGIN
            SELECT TOP (1)
                   @otherHint = CASE
                     WHEN S.MatchType = N'顯卡僅提示'
                          THEN CONCAT(N'⚠️ 偵測到顯卡簡稱「', S.Keyword, N'」：', S.CanonicalValue, N'（不直接帶入相符，請輸入實際數值）')
                     ELSE CONCAT(N'已辨識簡稱「', S.Keyword, N' → ', D.Name, N' = ', S.CanonicalValue, ISNULL(D.Unit, N''), N'」')
                   END
              FROM @allSynHits S
              JOIN dbo.SpecDefinition D ON D.SpecKey = S.SpecKey
             WHERE S.MatchBranch IN (1, 2)
             ORDER BY LEN(S.NormKeyword) DESC, S.SynonymID ASC;
        END
    END

    -- 2C. 主機板 (12) ↔ 顯示卡 (14) PCIe x16 插槽通用相容推論
    IF NOT EXISTS (SELECT 1 FROM @userSpecs WHERE SpecKey = 'pcie_slot')
    BEGIN
        DECLARE @pcieHintKw nvarchar(100) = NULL, @pcieHintCanon nvarchar(200) = NULL;

        IF @ItemCategoryID = 12
           AND (
                 @DeviceCategoryID = 14
                 OR (ISNULL(@DeviceCategoryID, 0) = 0 AND EXISTS (SELECT 1 FROM @hintedCats WHERE CategoryID = 14))
               )
        BEGIN
            SELECT TOP (1) @pcieHintKw = SampleKeyword, @pcieHintCanon = SampleCanon
              FROM @hintedCats WHERE CategoryID = 14;
            INSERT @userSpecs (SpecKey, RawInput, ValueText, NormValue, ValueNum, MatchNote)
            VALUES (
                'pcie_slot',
                COALESCE(@pcieHintKw, N'顯示卡'),
                N'PCIe x16',
                N'PCIEX16',
                NULL,
                CASE
                  WHEN @pcieHintCanon IS NOT NULL
                       THEN CONCAT(N'⚠️ 主機板與顯示卡「', @pcieHintKw, N'」皆採用 PCIe x16 插槽可直接安裝（', @pcieHintCanon, N'，請另確認機殼限長與電供瓦數）')
                  ELSE N'⚠️ 主機板與顯示卡皆採用標準 PCIe x16 插槽可直接安裝（記憶體無直接限制，請另確認機殼限長與電供瓦數）'
                END
            );
        END
        ELSE IF @ItemCategoryID = 14
           AND (
                 @DeviceCategoryID = 12
                 OR (
                      ISNULL(@DeviceCategoryID, 0) = 0
                      AND (
                            EXISTS (SELECT 1 FROM @hintedCats WHERE CategoryID = 12)
                         OR (EXISTS (SELECT 1 FROM @hintedCats WHERE CategoryID = 14) AND NOT EXISTS (SELECT 1 FROM @userSpecs))
                         OR (LEN(LTRIM(RTRIM(ISNULL(@FreeText, N'')))) = 0 AND NOT EXISTS (SELECT 1 FROM @rawSpecs))
                      )
                 )
               )
        BEGIN
            SELECT TOP (1) @pcieHintKw = SampleKeyword, @pcieHintCanon = SampleCanon
              FROM @hintedCats WHERE CategoryID IN (12, 14)
             ORDER BY CASE WHEN CategoryID = 12 THEN 0 ELSE 1 END;

            DECLARE @gpuSelfWarn nvarchar(200) = NULL;
            IF @pcieHintKw IS NOT NULL
            BEGIN
                SELECT @gpuSelfWarn = STRING_AGG(CanonicalValue, N'；')
                  FROM (
                      SELECT DISTINCT S.CanonicalValue
                        FROM dbo.SpecSynonym S
                       WHERE S.SpecKey IN ('gpu_recommended_psu_w', 'gpu_length_mm')
                         AND S.MatchType = N'顯卡僅提示'
                         AND (
                               S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_CompactSpecToken(@pcieHintKw) COLLATE Chinese_Taiwan_Stroke_CI_AI
                            OR S.NormKeyword COLLATE Chinese_Taiwan_Stroke_CI_AI = dbo.fn_NormalizeSpecToken(@pcieHintKw) COLLATE Chinese_Taiwan_Stroke_CI_AI
                         )
                  ) g;
            END

            INSERT @userSpecs (SpecKey, RawInput, ValueText, NormValue, ValueNum, MatchNote)
            VALUES (
                'pcie_slot',
                COALESCE(@pcieHintKw, N'主機板'),
                N'PCIe x16',
                N'PCIEX16',
                NULL,
                CASE
                  WHEN EXISTS (SELECT 1 FROM @hintedCats WHERE CategoryID = 12)
                       THEN CONCAT(N'⚠️ 主機板「', @pcieHintKw, N'」與顯示卡皆支援 PCIe x16 插槽可直接安裝（記憶體無直接關係，惟電供瓦數與機殼限長仍須確認）')
                  WHEN @gpuSelfWarn IS NOT NULL
                       THEN CONCAT(N'⚠️ 偵測到顯卡型號「', @pcieHintKw, N'」（', @gpuSelfWarn, N'）：顯示卡與主機板 PCIe x16 插槽通用可直接安裝，惟電供瓦數與機殼限長仍須確認')
                  ELSE N'⚠️ 顯示卡與標準主機板 PCIe x16 插槽通用可直接安裝，惟電供瓦數與機殼限長仍須確認'
                END
            );
        END
    END

    /* ---- 3. 未指定設備分類時：依偵測規格與品類過濾，無相關規則時回傳空集合（無適用規則） ---- */
    IF ISNULL(@DeviceCategoryID, 0) = 0
    BEGIN
        -- Case A: 顯示卡只對到主機板 PCIe（未輸入機殼/電供數值）時保留 12/15/16 以呈現「部分相容」
        IF @ItemCategoryID = 14
           AND EXISTS (SELECT 1 FROM @userSpecs WHERE SpecKey = 'pcie_slot')
           AND NOT EXISTS (SELECT 1 FROM @userSpecs WHERE SpecKey IN ('case_max_gpu_length_mm', 'psu_watt'))
        BEGIN
            -- 保留 12/15/16 規則讓使用者同時看到主機板 PCIe 相容與機殼/電供資料不足
            DECLARE @keepGpuPartial bit = 1;
        END
        -- Case B: 已有比對到適用規則的規格，只保留相符的設備分類規則
        ELSE IF EXISTS (SELECT 1 FROM @rules R JOIN @userSpecs U ON U.SpecKey = R.DeviceSpecKey)
        BEGIN
            DELETE R
              FROM @rules R
             WHERE R.DeviceCategoryID NOT IN (
                 SELECT DISTINCT R2.DeviceCategoryID
                   FROM @rules R2
                   JOIN @userSpecs U ON U.SpecKey = R2.DeviceSpecKey
             );
        END
        -- Case C: 有輸入內容但完全未比對到任何適用規格時，檢查品類交集，否則視為無適用規則
        ELSE IF LEN(LTRIM(RTRIM(ISNULL(@FreeText, N'')))) > 0 OR EXISTS (SELECT 1 FROM @rawSpecs)
        BEGIN
            IF EXISTS (SELECT 1 FROM @rules R JOIN @hintedCats H ON H.CategoryID = R.DeviceCategoryID)
            BEGIN
                DELETE R
                  FROM @rules R
                 WHERE R.DeviceCategoryID NOT IN (
                     SELECT DISTINCT R2.DeviceCategoryID
                       FROM @rules R2
                       JOIN @hintedCats H ON H.CategoryID = R2.DeviceCategoryID
                 );
            END
            ELSE
            BEGIN
                DELETE FROM @rules;
            END
        END
    END

    /* ---- 4. 逐條規則比對並回傳結果（含容錯解釋） ---- */
    ;WITH v AS (
        SELECT R.RuleID, R.DeviceCategoryID, R.DeviceCategoryName,
               R.Description, R.Operator, R.DataType,
               R.ItemSpecName, R.DeviceSpecName, R.Unit,
               U.RawInput AS RawDeviceInput,
               U.MatchNote,
               COALESCE(R.ItemText,   CONVERT(nvarchar(30), CAST(R.ItemNum AS float)))   AS ItemValue,
               COALESCE(U.ValueText,  CONVERT(nvarchar(30), CAST(U.ValueNum AS float))) AS DeviceValue,
               CASE
                 WHEN R.DataType = 'text'   AND (R.ItemText IS NULL OR U.ValueText IS NULL) THEN 0
                 WHEN R.DataType = 'number' AND (R.ItemNum  IS NULL OR U.ValueNum  IS NULL) THEN 0
                 WHEN R.DataType = 'text' AND R.ItemSpecKey = 'mb_form_factor' AND R.DeviceSpecKey = 'case_form_factor'
                      AND (
                            (R.ItemNorm = N'ATX'  AND U.NormValue = N'ATX')
                         OR (R.ItemNorm = N'MATX' AND U.NormValue IN (N'ATX', N'MATX'))
                         OR (R.ItemNorm = N'ITX'  AND U.NormValue IN (N'ATX', N'MATX', N'ITX'))
                      ) THEN 1
                 WHEN R.DataType = 'text' AND R.ItemSpecKey = 'case_form_factor' AND R.DeviceSpecKey = 'mb_form_factor'
                      AND (
                            (R.ItemNorm = N'ATX'  AND U.NormValue IN (N'ATX', N'MATX', N'ITX'))
                         OR (R.ItemNorm = N'MATX' AND U.NormValue IN (N'MATX', N'ITX'))
                         OR (R.ItemNorm = N'ITX'  AND U.NormValue = N'ITX')
                      ) THEN 1
                 WHEN R.DataType = 'text' AND R.Operator = '='
                      AND R.ItemNorm COLLATE Chinese_Taiwan_Stroke_CI_AI = U.NormValue COLLATE Chinese_Taiwan_Stroke_CI_AI
                      THEN 1
                 WHEN R.DataType = 'number' AND ((R.Operator = '='  AND R.ItemNum =  U.ValueNum)
                                              OR (R.Operator = '<=' AND R.ItemNum <= U.ValueNum)
                                              OR (R.Operator = '>=' AND R.ItemNum >= U.ValueNum))
                      THEN 1
                 WHEN R.DataType = 'number' AND @TolerancePct > 0
                      AND (
                            (R.Operator = '<=' AND R.ItemNum <= U.ValueNum * (1.0 + @TolerancePct / 100.0))
                         OR (R.Operator = '>=' AND R.ItemNum >= U.ValueNum * (1.0 - @TolerancePct / 100.0))
                         OR (R.Operator = '='  AND ABS(R.ItemNum - U.ValueNum) <= U.ValueNum * (@TolerancePct / 100.0))
                      )
                      THEN 2
                 ELSE 3
               END AS EvalCode
          FROM @rules R
          LEFT JOIN @userSpecs U ON U.SpecKey = R.DeviceSpecKey
    )
    SELECT RuleID,
           DeviceCategoryID,
           DeviceCategoryName,
           Description,
           Operator,
           ItemSpecName,
           DeviceSpecName,
           Unit,
           ItemValue,
           RawDeviceInput,
           DeviceValue,
           CASE
             WHEN EvalCode = 2 THEN CONCAT(
                 CASE WHEN MatchNote IS NOT NULL THEN CONCAT(MatchNote, N'；') ELSE N'' END,
                 N'啟用 ', CONVERT(nvarchar(10), CAST(@TolerancePct AS float)), N'% 數值容錯後通過')
             WHEN EvalCode = 0 AND MatchNote IS NULL AND @otherHint IS NOT NULL
                 THEN CONCAT(@otherHint, N'（本商品需比對「', DeviceSpecName, N'」）')
             ELSE MatchNote
           END AS MatchNote,
           CASE EvalCode
             WHEN 0 THEN N'資料不足'
             WHEN 1 THEN N'相容'
             WHEN 2 THEN N'相容'
             ELSE N'不相容'
           END AS Result,
           CASE EvalCode
             WHEN 0 THEN CONCAT(N'缺少',
                                CASE WHEN ItemValue   IS NULL THEN CONCAT(N'商品的「', ItemSpecName, N'」') ELSE N'' END,
                                CASE WHEN ItemValue   IS NULL AND DeviceValue IS NULL THEN N'與' ELSE N'' END,
                                CASE WHEN DeviceValue IS NULL THEN CONCAT(N'自訂設備的「', DeviceSpecName, N'」') ELSE N'' END,
                                N'，無法判斷')
             WHEN 2 THEN CONCAT(Description, N'：商品 ', ItemSpecName, N' = ', ItemValue, ISNULL(Unit, N''),
                                N'，自訂設備 ', DeviceSpecName, N' = ', DeviceValue, ISNULL(Unit, N''),
                                N'（已啟用 ±', CONVERT(nvarchar(10), CAST(@TolerancePct AS float)), N'% 容錯判定相容）')
             ELSE CONCAT(Description, N'：商品 ', ItemSpecName, N' = ', ItemValue, ISNULL(Unit, N''),
                         N'，自訂設備 ', DeviceSpecName, N' = ', DeviceValue, ISNULL(Unit, N''))
           END AS Reason
      FROM v
     ORDER BY DeviceCategoryID, RuleID;
END
GO

PRINT N'03_procedures.sql 完成';
GO
