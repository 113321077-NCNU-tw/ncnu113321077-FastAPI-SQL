/* =====================================================================
   01_tables.sql  資料表（依 ER/EER 設計 → Relational Mapping）
   設計說明請見 docs/02_資料庫設計.md
   規則：
     - 每個 table 都先判斷是否存在才建立（可重複執行）
     - 時間一律存 UTC：datetime2(3) + SYSUTCDATETIME()，由前端轉成台灣時間
     - 金額單位為新台幣「元」，用 int
     - 中文欄位一律用 nvarchar，只會有英數的欄位用 varchar
   ===================================================================== */
USE [$(DBName)];
GO

/* ---------- 1. 角色 Role（RBAC：User → Role → Permission） ---------- */
IF OBJECT_ID(N'dbo.Role', N'U') IS NULL
CREATE TABLE dbo.Role
(
    RoleID   tinyint     NOT NULL,
    RoleName varchar(20) NOT NULL,
    CONSTRAINT PK_Role PRIMARY KEY (RoleID),
    CONSTRAINT UQ_Role_RoleName UNIQUE (RoleName)
);
GO

/* ---------- 2. 會員 Member ---------- */
IF OBJECT_ID(N'dbo.Member', N'U') IS NULL
CREATE TABLE dbo.Member
(
    MemberID     int IDENTITY(1,1) NOT NULL,
    Account      varchar(30)   NOT NULL,          -- 登入帳號（英數底線）
    Email        varchar(254)  NOT NULL,
    DisplayName  nvarchar(30)  NOT NULL,          -- 顯示名稱
    PasswordHash varchar(100)  NOT NULL,          -- bcrypt 雜湊，絕不存明碼
    RoleID       tinyint       NOT NULL CONSTRAINT DF_Member_RoleID DEFAULT (2),
    Status       varchar(10)   NOT NULL CONSTRAINT DF_Member_Status DEFAULT ('Active'),
    CreatedAt    datetime2(3)  NOT NULL CONSTRAINT DF_Member_CreatedAt DEFAULT (SYSUTCDATETIME()),
    LastLoginAt  datetime2(3)  NULL,
    CONSTRAINT PK_Member PRIMARY KEY (MemberID),
    CONSTRAINT UQ_Member_Account UNIQUE (Account),
    CONSTRAINT UQ_Member_Email UNIQUE (Email),
    CONSTRAINT FK_Member_Role FOREIGN KEY (RoleID) REFERENCES dbo.Role (RoleID),
    CONSTRAINT CK_Member_Status CHECK (Status IN ('Active', 'Suspended')),
    CONSTRAINT CK_Member_Account CHECK (LEN(Account) >= 3 AND Account NOT LIKE '%[^A-Za-z0-9_]%'),
    CONSTRAINT CK_Member_Email CHECK (Email LIKE '_%@_%._%')
);
GO

/* ---------- 3. 商品分類 Category（樹狀：自我參照 1:N） ----------
   參考 TravelTest 的 Class 設計保留 IDPath / NamePath / nLevel，
   IDPath 格式 '/0/10/11/'，查子孫分類只要 LIKE '/0/10/%'，不需遞迴。 */
IF OBJECT_ID(N'dbo.Category', N'U') IS NULL
CREATE TABLE dbo.Category
(
    CategoryID int           NOT NULL,          -- 手動指定（同 TravelTest CID）
    ParentID   int           NULL,              -- 根節點為 NULL
    Name       nvarchar(50)  NOT NULL,
    IDPath     varchar(100)  NOT NULL,
    NamePath   nvarchar(200) NOT NULL,
    nLevel     tinyint       NOT NULL,          -- 與根節點的距離
    SortOrder  smallint      NOT NULL CONSTRAINT DF_Category_SortOrder DEFAULT (0),
    CONSTRAINT PK_Category PRIMARY KEY (CategoryID),
    CONSTRAINT FK_Category_Parent FOREIGN KEY (ParentID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT UQ_Category_IDPath UNIQUE (IDPath),
    CONSTRAINT UQ_Category_Parent_Name UNIQUE (ParentID, Name)
);
GO

/* ---------- 4. 規格定義 SpecDefinition / 分類可用規格 CategorySpec ----------
   EER：電腦零件 / 影音設備 / 攝影器材 是 Item 的 disjoint specialization，
   每個子類別有不同屬性 → 用「規格定義 + 分類對應」實作，新增品類不必改 schema。 */
IF OBJECT_ID(N'dbo.SpecDefinition', N'U') IS NULL
CREATE TABLE dbo.SpecDefinition
(
    SpecKey  varchar(40)  NOT NULL,
    Name     nvarchar(50) NOT NULL,
    DataType varchar(10)  NOT NULL,              -- text / number
    Unit     nvarchar(10) NULL,
    CONSTRAINT PK_SpecDefinition PRIMARY KEY (SpecKey),
    CONSTRAINT CK_SpecDefinition_DataType CHECK (DataType IN ('text', 'number'))
);
GO

IF OBJECT_ID(N'dbo.CategorySpec', N'U') IS NULL
CREATE TABLE dbo.CategorySpec
(
    CategoryID int         NOT NULL,
    SpecKey    varchar(40) NOT NULL,
    IsRequired bit         NOT NULL CONSTRAINT DF_CategorySpec_IsRequired DEFAULT (0),
    SortOrder  smallint    NOT NULL CONSTRAINT DF_CategorySpec_SortOrder DEFAULT (0),
    CONSTRAINT PK_CategorySpec PRIMARY KEY (CategoryID, SpecKey),
    CONSTRAINT FK_CategorySpec_Category FOREIGN KEY (CategoryID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT FK_CategorySpec_Spec FOREIGN KEY (SpecKey) REFERENCES dbo.SpecDefinition (SpecKey)
);
GO

/* ---------- 5. 商品 Item（含原始商品資訊） ---------- */
IF OBJECT_ID(N'dbo.Item', N'U') IS NULL
CREATE TABLE dbo.Item
(
    ItemID        int IDENTITY(1,1) NOT NULL,
    SellerID      int            NOT NULL,
    CategoryID    int            NOT NULL,
    Title         nvarchar(100)  NOT NULL,
    Description   nvarchar(2000) NULL,
    ItemCondition varchar(10)    NOT NULL,
    OriginalBrand nvarchar(50)   NOT NULL,       -- 原廠品牌（必填：有效商品資訊）
    OriginalModel nvarchar(100)  NOT NULL,       -- 原廠型號
    OriginalURL   varchar(400)   NOT NULL,       -- 原廠商品頁連結
    IsTest        bit            NOT NULL CONSTRAINT DF_Item_IsTest DEFAULT (0), -- 測試用商品（僅 Admin 可檢視/使用）
    CreatedAt     datetime2(3)   NOT NULL CONSTRAINT DF_Item_CreatedAt DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_Item PRIMARY KEY (ItemID),
    CONSTRAINT FK_Item_Seller FOREIGN KEY (SellerID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT FK_Item_Category FOREIGN KEY (CategoryID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT CK_Item_Condition CHECK (ItemCondition IN ('New', 'LikeNew', 'Good', 'Fair', 'ForParts')),
    CONSTRAINT CK_Item_OriginalURL CHECK (OriginalURL LIKE 'https://_%' OR OriginalURL LIKE 'http://_%')
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Item_Category_IsTest')
    CREATE INDEX IX_Item_Category_IsTest ON dbo.Item (CategoryID, IsTest) INCLUDE (SellerID, Title, ItemCondition);
GO

/* ---------- 6. 商品規格值 ItemSpec（Item × SpecDefinition 的 M:N） ---------- */
IF OBJECT_ID(N'dbo.ItemSpec', N'U') IS NULL
CREATE TABLE dbo.ItemSpec
(
    ItemID    int           NOT NULL,
    SpecKey   varchar(40)   NOT NULL,
    ValueText nvarchar(100) NULL,                -- DataType = text
    ValueNum  decimal(10,2) NULL,                -- DataType = number（才能做 <=、>= 比較）
    CONSTRAINT PK_ItemSpec PRIMARY KEY (ItemID, SpecKey),
    CONSTRAINT FK_ItemSpec_Item FOREIGN KEY (ItemID) REFERENCES dbo.Item (ItemID),
    CONSTRAINT FK_ItemSpec_Spec FOREIGN KEY (SpecKey) REFERENCES dbo.SpecDefinition (SpecKey),
    CONSTRAINT CK_ItemSpec_Value CHECK (ValueText IS NOT NULL OR ValueNum IS NOT NULL)
);
GO

/* ---------- 7. 商品圖片 ItemImage（需審核，篩選有效圖片） ---------- */
IF OBJECT_ID(N'dbo.ItemImage', N'U') IS NULL
CREATE TABLE dbo.ItemImage
(
    ImageID      int IDENTITY(1,1) NOT NULL,
    ItemID       int           NOT NULL,
    ImageURL     varchar(400)  NOT NULL,
    SortOrder    tinyint       NOT NULL CONSTRAINT DF_ItemImage_SortOrder DEFAULT (0),
    ReviewStatus varchar(10)   NOT NULL CONSTRAINT DF_ItemImage_ReviewStatus DEFAULT ('Pending'),
    ReviewedBy   int           NULL,
    ReviewedAt   datetime2(3)  NULL,
    RejectReason nvarchar(100) NULL,
    CONSTRAINT PK_ItemImage PRIMARY KEY (ImageID),
    CONSTRAINT FK_ItemImage_Item FOREIGN KEY (ItemID) REFERENCES dbo.Item (ItemID),
    CONSTRAINT FK_ItemImage_Reviewer FOREIGN KEY (ReviewedBy) REFERENCES dbo.Member (MemberID),
    CONSTRAINT CK_ItemImage_Status CHECK (ReviewStatus IN ('Pending', 'Approved', 'Rejected')),
    CONSTRAINT CK_ItemImage_URL CHECK (ImageURL LIKE 'https://_%')
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemImage_Item_Review')
    CREATE INDEX IX_ItemImage_Item_Review ON dbo.ItemImage (ItemID, ReviewStatus, SortOrder, ImageID) INCLUDE (ImageURL);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemImage_Approved_Cover')
    CREATE INDEX IX_ItemImage_Approved_Cover ON dbo.ItemImage (ItemID, SortOrder, ImageID) INCLUDE (ImageURL) WHERE ReviewStatus = 'Approved';
GO

/* ---------- 8. 拍賣 Auction ---------- */
IF OBJECT_ID(N'dbo.Auction', N'U') IS NULL
CREATE TABLE dbo.Auction
(
    AuctionID       int IDENTITY(1,1) NOT NULL,
    ItemID          int          NOT NULL,
    StartPrice      int          NOT NULL,       -- 起標價
    ReservePrice    int          NULL,           -- 底價（不公開金額，只公開「是否已達底價」）
    BidIncrement    int          NOT NULL CONSTRAINT DF_Auction_BidIncrement DEFAULT (50),
    StartTime       datetime2(3) NOT NULL CONSTRAINT DF_Auction_StartTime DEFAULT (SYSUTCDATETIME()),
    EndTime         datetime2(3) NOT NULL,       -- 目前結標時間（延標會往後推）
    OriginalEndTime datetime2(3) NOT NULL,       -- 原定結標時間（透明紀錄）
    ExtendWindowSec int          NOT NULL CONSTRAINT DF_Auction_ExtendWindowSec DEFAULT (120), -- 結標前幾秒內出價會延標
    ExtendSec       int          NOT NULL CONSTRAINT DF_Auction_ExtendSec DEFAULT (120),       -- 延標後距結標的秒數
    MaxExtendCount  int          NOT NULL CONSTRAINT DF_Auction_MaxExtendCount DEFAULT (30),
    ExtendCount     int          NOT NULL CONSTRAINT DF_Auction_ExtendCount DEFAULT (0),
    Status          varchar(10)  NOT NULL CONSTRAINT DF_Auction_Status DEFAULT ('Active'),
    CurrentPrice    int          NULL,           -- 目前最高價，尚無出價為 NULL
    BidCount        int          NOT NULL CONSTRAINT DF_Auction_BidCount DEFAULT (0),
    CommentCount    int          NOT NULL CONSTRAINT DF_Auction_CommentCount DEFAULT (0),
    HighestBidID    bigint       NULL,
    LastBidTime     datetime2(3) NULL,           -- 最後有效出價時間（加速毫秒跳價判定，免掃 Bid）
    WindowBasePrice int          NULL,           -- 近 2 秒跳價視窗基準價
    WindowStartTime datetime2(3) NULL,           -- 近 2 秒跳價視窗起點
    BiddingPaused   bit          NOT NULL CONSTRAINT DF_Auction_BiddingPaused DEFAULT (0), -- 是否暫停競標服務
    ClosedAt        datetime2(3) NULL,
    RowVer          rowversion,                  -- 樂觀鎖可用的版本號
    CONSTRAINT PK_Auction PRIMARY KEY (AuctionID),
    CONSTRAINT FK_Auction_Item FOREIGN KEY (ItemID) REFERENCES dbo.Item (ItemID),
    CONSTRAINT CK_Auction_Status CHECK (Status IN ('Active', 'Sold', 'Unsold', 'Cancelled')),
    CONSTRAINT CK_Auction_Price CHECK (StartPrice >= 1 AND BidIncrement >= 1
                                       AND (ReservePrice IS NULL OR ReservePrice >= StartPrice)),
    CONSTRAINT CK_Auction_Time CHECK (EndTime > StartTime AND OriginalEndTime > StartTime),
    CONSTRAINT CK_Auction_Extend CHECK (ExtendWindowSec BETWEEN 0 AND 3600 AND ExtendSec BETWEEN 0 AND 3600
                                        AND ExtendCount <= MaxExtendCount)
);
GO
-- 同一件商品同時只能有一場進行中的拍賣（filtered unique index）
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_Auction_Item_Active')
    CREATE UNIQUE INDEX UX_Auction_Item_Active ON dbo.Auction (ItemID) WHERE Status = 'Active';
-- 背景排程找「已到期仍 Active」的拍賣
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Auction_Status_EndTime')
    CREATE INDEX IX_Auction_Status_EndTime ON dbo.Auction (Status, EndTime);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Auction_ItemID')
    CREATE INDEX IX_Auction_ItemID ON dbo.Auction (ItemID) INCLUDE (Status, BiddingPaused, StartPrice, CurrentPrice, BidCount, CommentCount, StartTime, EndTime, ExtendCount);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Auction_Status_Paused_EndTime')
    CREATE INDEX IX_Auction_Status_Paused_EndTime ON dbo.Auction (Status, BiddingPaused, EndTime) INCLUDE (ItemID, StartPrice, CurrentPrice, BidCount, CommentCount, StartTime, ExtendCount);
GO

/* ---------- 9. 出價 Bid（一場拍賣的所有出價，只新增不修改） ---------- */
IF OBJECT_ID(N'dbo.Bid', N'U') IS NULL
CREATE TABLE dbo.Bid
(
    BidID     bigint IDENTITY(1,1) NOT NULL,
    AuctionID int          NOT NULL,
    BidderID  int          NOT NULL,
    Amount    int          NOT NULL,
    BidTime   datetime2(3) NOT NULL CONSTRAINT DF_Bid_BidTime DEFAULT (SYSUTCDATETIME()),
    ClientIP  varchar(45)  NULL,                 -- 稽核用（IPv6 最長 45 字元）
    CONSTRAINT PK_Bid PRIMARY KEY (BidID),
    CONSTRAINT FK_Bid_Auction FOREIGN KEY (AuctionID) REFERENCES dbo.Auction (AuctionID),
    CONSTRAINT FK_Bid_Bidder FOREIGN KEY (BidderID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT CK_Bid_Amount CHECK (Amount > 0),
    -- 同一場拍賣不可能有兩筆同金額 → 最高價唯一，得標者判定不會有平手
    CONSTRAINT UQ_Bid_Auction_Amount UNIQUE (AuctionID, Amount)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Bid_Bidder')
    CREATE INDEX IX_Bid_Bidder ON dbo.Bid (BidderID, AuctionID) INCLUDE (Amount);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Bid_Auction_BidTime')
    CREATE INDEX IX_Bid_Auction_BidTime ON dbo.Bid (AuctionID, BidTime DESC) INCLUDE (Amount, BidderID);
GO
IF OBJECT_ID(N'dbo.FK_Auction_HighestBid', N'F') IS NULL
    ALTER TABLE dbo.Auction ADD CONSTRAINT FK_Auction_HighestBid
        FOREIGN KEY (HighestBidID) REFERENCES dbo.Bid (BidID);
GO

/* ---------- 10. 留言 AuctionComment（不實體刪除，只隱藏 → 留言數永遠正確） ---------- */
IF OBJECT_ID(N'dbo.AuctionComment', N'U') IS NULL
CREATE TABLE dbo.AuctionComment
(
    CommentID    bigint IDENTITY(1,1) NOT NULL,
    AuctionID    int           NOT NULL,
    MemberID     int           NOT NULL,
    Content      nvarchar(500) NOT NULL,
    CreatedAt    datetime2(3)  NOT NULL CONSTRAINT DF_AuctionComment_CreatedAt DEFAULT (SYSUTCDATETIME()),
    IsHidden     bit           NOT NULL CONSTRAINT DF_AuctionComment_IsHidden DEFAULT (0),
    HiddenBy     int           NULL,
    HiddenReason nvarchar(100) NULL,
    CONSTRAINT PK_AuctionComment PRIMARY KEY (CommentID),
    CONSTRAINT FK_AuctionComment_Auction FOREIGN KEY (AuctionID) REFERENCES dbo.Auction (AuctionID),
    CONSTRAINT FK_AuctionComment_Member FOREIGN KEY (MemberID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT FK_AuctionComment_HiddenBy FOREIGN KEY (HiddenBy) REFERENCES dbo.Member (MemberID),
    CONSTRAINT CK_AuctionComment_Content CHECK (LEN(LTRIM(RTRIM(Content))) > 0)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_AuctionComment_Auction')
    CREATE INDEX IX_AuctionComment_Auction ON dbo.AuctionComment (AuctionID, CreatedAt);
GO

/* ---------- 11. 交易紀錄 Deal（得標後產生；棄標紀錄也在這裡） ---------- */
IF OBJECT_ID(N'dbo.Deal', N'U') IS NULL
CREATE TABLE dbo.Deal
(
    DealID        int IDENTITY(1,1) NOT NULL,
    AuctionID     int           NOT NULL,
    BuyerID       int           NOT NULL,
    WinningBidID  bigint        NOT NULL,
    FinalPrice    int           NOT NULL,
    Status        varchar(10)   NOT NULL CONSTRAINT DF_Deal_Status DEFAULT ('Pending'),
    CreatedAt     datetime2(3)  NOT NULL CONSTRAINT DF_Deal_CreatedAt DEFAULT (SYSUTCDATETIME()),
    DeadlineAt    datetime2(3)  NOT NULL,        -- 應完成交易期限
    ClosedAt      datetime2(3)  NULL,
    AbandonReason nvarchar(200) NULL,
    CONSTRAINT PK_Deal PRIMARY KEY (DealID),
    CONSTRAINT UQ_Deal_Auction UNIQUE (AuctionID),      -- 一場拍賣最多一筆交易（1:1）
    CONSTRAINT FK_Deal_Auction FOREIGN KEY (AuctionID) REFERENCES dbo.Auction (AuctionID),
    CONSTRAINT FK_Deal_Buyer FOREIGN KEY (BuyerID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT FK_Deal_WinningBid FOREIGN KEY (WinningBidID) REFERENCES dbo.Bid (BidID),
    CONSTRAINT CK_Deal_Status CHECK (Status IN ('Pending', 'Completed', 'Abandoned'))
);
GO

/* ---------- 12. 檢舉 / 申訴 Report（流標、棄標、不實商品的應對管道） ---------- */
IF OBJECT_ID(N'dbo.Report', N'U') IS NULL
CREATE TABLE dbo.Report
(
    ReportID   int IDENTITY(1,1) NOT NULL,
    ReporterID int            NOT NULL,
    AuctionID  int            NOT NULL,
    DealID     int            NULL,
    ReportType varchar(20)    NOT NULL,
    Content    nvarchar(1000) NOT NULL,
    Status     varchar(10)    NOT NULL CONSTRAINT DF_Report_Status DEFAULT ('Open'),
    CreatedAt  datetime2(3)   NOT NULL CONSTRAINT DF_Report_CreatedAt DEFAULT (SYSUTCDATETIME()),
    HandledBy  int            NULL,
    HandledAt  datetime2(3)   NULL,
    Resolution nvarchar(500)  NULL,
    CONSTRAINT PK_Report PRIMARY KEY (ReportID),
    CONSTRAINT FK_Report_Reporter FOREIGN KEY (ReporterID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT FK_Report_Auction FOREIGN KEY (AuctionID) REFERENCES dbo.Auction (AuctionID),
    CONSTRAINT FK_Report_Deal FOREIGN KEY (DealID) REFERENCES dbo.Deal (DealID),
    CONSTRAINT FK_Report_HandledBy FOREIGN KEY (HandledBy) REFERENCES dbo.Member (MemberID),
    CONSTRAINT CK_Report_Type CHECK (ReportType IN ('Abandon', 'FakeItem', 'InvalidImage', 'Comment', 'Other')),
    CONSTRAINT CK_Report_Status CHECK (Status IN ('Open', 'Resolved', 'Rejected'))
);
GO

/* ---------- 13. 會員自己的設備 MemberDevice / DeviceSpec（相容性檢查用） ---------- */
IF OBJECT_ID(N'dbo.MemberDevice', N'U') IS NULL
CREATE TABLE dbo.MemberDevice
(
    DeviceID   int IDENTITY(1,1) NOT NULL,
    MemberID   int           NOT NULL,
    CategoryID int           NOT NULL,
    Name       nvarchar(50)  NOT NULL,
    CreatedAt  datetime2(3)  NOT NULL CONSTRAINT DF_MemberDevice_CreatedAt DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_MemberDevice PRIMARY KEY (DeviceID),
    CONSTRAINT FK_MemberDevice_Member FOREIGN KEY (MemberID) REFERENCES dbo.Member (MemberID),
    CONSTRAINT FK_MemberDevice_Category FOREIGN KEY (CategoryID) REFERENCES dbo.Category (CategoryID)
);
GO

IF OBJECT_ID(N'dbo.DeviceSpec', N'U') IS NULL
CREATE TABLE dbo.DeviceSpec
(
    DeviceID  int           NOT NULL,
    SpecKey   varchar(40)   NOT NULL,
    ValueText nvarchar(100) NULL,
    ValueNum  decimal(10,2) NULL,
    CONSTRAINT PK_DeviceSpec PRIMARY KEY (DeviceID, SpecKey),
    CONSTRAINT FK_DeviceSpec_Device FOREIGN KEY (DeviceID) REFERENCES dbo.MemberDevice (DeviceID) ON DELETE CASCADE,
    CONSTRAINT FK_DeviceSpec_Spec FOREIGN KEY (SpecKey) REFERENCES dbo.SpecDefinition (SpecKey),
    CONSTRAINT CK_DeviceSpec_Value CHECK (ValueText IS NOT NULL OR ValueNum IS NOT NULL)
);
GO

/* ---------- 14. 相容規則 CompatibilityRule ----------
   語意：「商品規格(ItemSpecKey)  Operator  設備規格(DeviceSpecKey)」
   例：顯示卡 gpu_length_mm <= 機殼 case_max_gpu_length_mm */
IF OBJECT_ID(N'dbo.CompatibilityRule', N'U') IS NULL
CREATE TABLE dbo.CompatibilityRule
(
    RuleID           int IDENTITY(1,1) NOT NULL,
    ItemCategoryID   int           NOT NULL,
    DeviceCategoryID int           NOT NULL,
    ItemSpecKey      varchar(40)   NOT NULL,
    Operator         varchar(2)    NOT NULL,
    DeviceSpecKey    varchar(40)   NOT NULL,
    Description      nvarchar(200) NOT NULL,
    CONSTRAINT PK_CompatibilityRule PRIMARY KEY (RuleID),
    CONSTRAINT FK_CompatibilityRule_ItemCategory FOREIGN KEY (ItemCategoryID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT FK_CompatibilityRule_DeviceCategory FOREIGN KEY (DeviceCategoryID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT FK_CompatibilityRule_ItemSpec FOREIGN KEY (ItemSpecKey) REFERENCES dbo.SpecDefinition (SpecKey),
    CONSTRAINT FK_CompatibilityRule_DeviceSpec FOREIGN KEY (DeviceSpecKey) REFERENCES dbo.SpecDefinition (SpecKey),
    CONSTRAINT CK_CompatibilityRule_Operator CHECK (Operator IN ('=', '<=', '>=')),
    CONSTRAINT UQ_CompatibilityRule UNIQUE (ItemCategoryID, DeviceCategoryID, ItemSpecKey, DeviceSpecKey)
);
GO

/* ---------- 15. 稽核日誌 AuditLog（STRIDE：Repudiation 不可否認） ---------- */
IF OBJECT_ID(N'dbo.AuditLog', N'U') IS NULL
CREATE TABLE dbo.AuditLog
(
    LogID      bigint IDENTITY(1,1) NOT NULL,
    MemberID   int           NULL,               -- NULL = 系統排程
    Action     varchar(40)   NOT NULL,
    TargetType varchar(20)   NULL,
    TargetID   bigint        NULL,
    Detail     nvarchar(400) NULL,
    ClientIP   varchar(45)   NULL,
    CreatedAt  datetime2(3)  NOT NULL CONSTRAINT DF_AuditLog_CreatedAt DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_AuditLog PRIMARY KEY (LogID)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_AuditLog_Target')
    CREATE INDEX IX_AuditLog_Target ON dbo.AuditLog (TargetType, TargetID);
GO

/* ---------- 16. 規格同義詞與關鍵字知識庫 SpecSynonym（多語系 / 型號關鍵字 / 容錯正規化） ---------- */
IF OBJECT_ID(N'dbo.SpecSynonym', N'U') IS NULL
CREATE TABLE dbo.SpecSynonym
(
    SynonymID      int IDENTITY(1,1) NOT NULL,
    SpecKey        varchar(40)   NOT NULL,
    CanonicalValue nvarchar(100) NOT NULL,
    Keyword        nvarchar(100) NOT NULL,
    NormKeyword    nvarchar(100) NOT NULL,
    CategoryHintID int           NULL,
    MatchType      nvarchar(20)  NOT NULL CONSTRAINT DF_SpecSynonym_MatchType DEFAULT (N'同義詞'),
    CONSTRAINT PK_SpecSynonym PRIMARY KEY (SynonymID),
    CONSTRAINT FK_SpecSynonym_Spec FOREIGN KEY (SpecKey) REFERENCES dbo.SpecDefinition (SpecKey),
    CONSTRAINT FK_SpecSynonym_Category FOREIGN KEY (CategoryHintID) REFERENCES dbo.Category (CategoryID),
    CONSTRAINT UQ_SpecSynonym_Spec_Norm UNIQUE (SpecKey, NormKeyword)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_SpecSynonym_SpecKey_Cover')
    CREATE INDEX IX_SpecSynonym_SpecKey_Cover ON dbo.SpecSynonym (SpecKey, NormKeyword) INCLUDE (CanonicalValue, Keyword, CategoryHintID, MatchType);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_SpecSynonym_CatHint_Cover')
    CREATE INDEX IX_SpecSynonym_CatHint_Cover ON dbo.SpecSynonym (CategoryHintID, NormKeyword) INCLUDE (Keyword, CanonicalValue, MatchType) WHERE CategoryHintID IS NOT NULL;
GO

/* ---------- 17. 競標失敗紀錄 BidFailureLog（被高價快速搶標／落後時寫入稽核） ---------- */
IF OBJECT_ID(N'dbo.BidFailureLog', N'U') IS NULL
CREATE TABLE dbo.BidFailureLog
(
    FailureID         bigint IDENTITY(1,1) NOT NULL,
    AuctionID         int           NOT NULL,
    BidderID          int           NOT NULL,
    AttemptAmount     int           NOT NULL,
    CurrentPrice      int           NULL,
    MinNextBid        int           NOT NULL,
    PrevBidDeltaMs    bigint        NULL,
    PriceJumpAmount   int           NULL,
    IsRapidJumpOutbid bit           NOT NULL CONSTRAINT DF_BidFailureLog_Rapid DEFAULT (0),
    FailReason        nvarchar(250) NOT NULL,
    FailedAt          datetime2(3)  NOT NULL CONSTRAINT DF_BidFailureLog_FailedAt DEFAULT (SYSUTCDATETIME()),
    ClientIP          varchar(45)   NULL,
    CONSTRAINT PK_BidFailureLog PRIMARY KEY (FailureID),
    CONSTRAINT FK_BidFailureLog_Auction FOREIGN KEY (AuctionID) REFERENCES dbo.Auction (AuctionID),
    CONSTRAINT FK_BidFailureLog_Bidder FOREIGN KEY (BidderID) REFERENCES dbo.Member (MemberID)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_BidFailureLog_Auction_Bidder')
    CREATE INDEX IX_BidFailureLog_Auction_Bidder ON dbo.BidFailureLog (AuctionID, BidderID, FailedAt DESC);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_BidFailureLog_Bidder_Time')
    CREATE INDEX IX_BidFailureLog_Bidder_Time ON dbo.BidFailureLog (BidderID, FailedAt DESC);
GO

PRINT N'01_tables.sql 完成';
GO
