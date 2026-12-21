/* =====================================================================
   02_views.sql  給 API 讀取的 Views（命名規則沿用課程：vd_xxx）
   原則（SQL Views for FastAPI - 資安設計）：
     - API 帳號只能 SELECT views，不能直接讀 tables → 欄位最小化
     - 敏感欄位（PasswordHash、Email、底價金額、出價者完整帳號）不進 view
     - 每個 view 第一欄是 API 查詢用的參數欄位（pcid / cid / aid / mid ...）
   ===================================================================== */
USE [$(DBName)];
GO

/* ---------- 分類：某分類的直接子分類 + 進行中拍賣數（同 vd_subclass） ----------
   GET /api/public/category/pcid/0 */
CREATE OR ALTER VIEW dbo.vd_category AS
SELECT P.CategoryID AS pcid,
       C.CategoryID AS cid,
       C.Name,
       C.NamePath,
       C.nLevel,
       C.SortOrder,
       CAST(CASE WHEN EXISTS (SELECT 1 FROM dbo.Category X WHERE X.ParentID = C.CategoryID)
                 THEN 0 ELSE 1 END AS bit) AS IsLeaf,
       (SELECT COUNT(*)
          FROM dbo.Category D
          JOIN dbo.Item I    ON I.CategoryID = D.CategoryID
          JOIN dbo.Auction A ON A.ItemID = I.ItemID AND A.Status = 'Active'
         WHERE D.IDPath LIKE C.IDPath + '%'
           AND I.IsTest = 0
           AND A.BiddingPaused = 0) AS ActiveCount
  FROM dbo.Category P
  JOIN dbo.Category C ON C.ParentID = P.CategoryID;
GO

/* ---------- 分類樹：某節點底下所有子孫（刊登 / 設備表單的下拉選單用） ----------
   GET /api/public/categorytree/rootid/0 */
CREATE OR ALTER VIEW dbo.vd_categorytree AS
SELECT R.CategoryID AS rootid,
       C.CategoryID AS cid,
       C.ParentID,
       C.Name,
       C.NamePath,
       C.nLevel,
       C.SortOrder,
       C.IDPath,
       CAST(CASE WHEN EXISTS (SELECT 1 FROM dbo.Category X WHERE X.ParentID = C.CategoryID)
                 THEN 0 ELSE 1 END AS bit) AS IsLeaf,
       (SELECT COUNT(*)
          FROM dbo.Category D
          JOIN dbo.Item I    ON I.CategoryID = D.CategoryID
          JOIN dbo.Auction A ON A.ItemID = I.ItemID AND A.Status = 'Active'
         WHERE D.IDPath LIKE C.IDPath + '%'
           AND I.IsTest = 0
           AND A.BiddingPaused = 0) AS ActiveCount
  FROM dbo.Category R
  JOIN dbo.Category C ON C.IDPath LIKE R.IDPath + '_%';      -- 只要子孫，不含自己
GO

/* ---------- 某分類（含子孫分類）可填的規格 ----------
   刊登時：葉節點分類會繼承祖先分類的規格定義
   GET /api/public/categoryspec/cid/14 */
CREATE OR ALTER VIEW dbo.vd_categoryspec AS
SELECT C.CategoryID AS cid,
       S.SpecKey,
       S.Name,
       S.DataType,
       S.Unit,
       CS.IsRequired,
       CS.SortOrder
  FROM dbo.Category C
  JOIN dbo.Category A        ON C.IDPath LIKE A.IDPath + '%'  -- A = C 自己或祖先
  JOIN dbo.CategorySpec CS   ON CS.CategoryID = A.CategoryID
  JOIN dbo.SpecDefinition S  ON S.SpecKey = CS.SpecKey;
GO

/* ---------- 拍賣列表：某分類（含子孫分類）的所有拍賣 ----------
   GET /api/public/auctionlist/cid/10 */
CREATE OR ALTER VIEW dbo.vd_auctionlist AS
SELECT P.CategoryID                            AS cid,
       A.AuctionID                             AS aid,
       I.Title,
       C.Name                                  AS CategoryName,
       I.ItemCondition,
       A.Status,
       I.IsTest,
       A.BiddingPaused,
       ISNULL(A.CurrentPrice, A.StartPrice)    AS Price,
       A.BidCount,
       A.CommentCount,
       A.StartTime,
       A.EndTime,
       A.ExtendCount,
       M.DisplayName                           AS SellerName,
       (SELECT TOP (1) G.ImageURL
          FROM dbo.ItemImage G
         WHERE G.ItemID = I.ItemID AND G.ReviewStatus = 'Approved'
         ORDER BY G.SortOrder, G.ImageID)      AS CoverImage
  FROM dbo.Category P
  JOIN dbo.Category C ON C.IDPath LIKE P.IDPath + '%'
  JOIN dbo.Item I     ON I.CategoryID = C.CategoryID
  JOIN dbo.Auction A  ON A.ItemID = I.ItemID
  JOIN dbo.Member M   ON M.MemberID = I.SellerID
 WHERE A.Status <> 'Cancelled';
GO

/* ---------- 單一拍賣詳細資訊 ----------
   GET /api/public/auction/aid/1 */
CREATE OR ALTER VIEW dbo.vd_auction AS
SELECT A.AuctionID AS aid,
       I.ItemID,
       I.Title,
       I.Description,
       I.ItemCondition,
       I.OriginalBrand,
       I.OriginalModel,
       I.OriginalURL,
       C.CategoryID,
       C.NamePath                                   AS CategoryPath,
       I.SellerID,
       S.DisplayName                                AS SellerName,
       A.Status,
       I.IsTest,
       A.BiddingPaused,
       A.StartPrice,
       A.BidIncrement,
       A.CurrentPrice,
       CASE WHEN A.CurrentPrice IS NULL THEN A.StartPrice
            ELSE A.CurrentPrice + A.BidIncrement END AS MinNextBid,
       CAST(CASE WHEN A.ReservePrice IS NULL THEN NULL
                 WHEN A.CurrentPrice >= A.ReservePrice THEN 1 ELSE 0 END AS bit) AS ReserveMet, -- 只透露是否達底價
       CAST(CASE WHEN A.ReservePrice IS NULL THEN 0 ELSE 1 END AS bit) AS HasReserve,
       A.BidCount,
       A.CommentCount,
       A.StartTime,
       A.EndTime,
       A.OriginalEndTime,
       A.ExtendCount,
       A.MaxExtendCount,
       A.ExtendWindowSec,
       A.ExtendSec,
       A.ClosedAt,
       CASE WHEN A.Status = 'Sold'
            THEN LEFT(W.Account, 1) + '***' + RIGHT(W.Account, 1) END AS WinnerMask,
       D.Status AS DealStatus
  FROM dbo.Auction A
  JOIN dbo.Item I     ON I.ItemID = A.ItemID
  JOIN dbo.Category C ON C.CategoryID = I.CategoryID
  JOIN dbo.Member S   ON S.MemberID = I.SellerID
  LEFT JOIN dbo.Deal D   ON D.AuctionID = A.AuctionID
  LEFT JOIN dbo.Member W ON W.MemberID = D.BuyerID
 WHERE A.Status <> 'Cancelled';
GO

/* ---------- 拍賣輕量中繼資料（供子資料權限隔離、相容性快取與出價閘道使用） ---------- */
CREATE OR ALTER VIEW dbo.vd_auction_meta AS
SELECT A.AuctionID AS aid,
       I.ItemID,
       I.CategoryID,
       I.SellerID,
       I.IsTest,
       A.Status,
       A.BiddingPaused,
       A.StartPrice,
       A.BidIncrement,
       A.CurrentPrice,
       A.BidCount,
       A.EndTime,
       A.ExtendCount,
       A.LastBidTime,
       A.WindowBasePrice,
       A.WindowStartTime
  FROM dbo.Auction A
  JOIN dbo.Item I ON I.ItemID = A.ItemID;
GO

/* ---------- 出價紀錄（透明：次數、金額、時間全部公開；出價者遮罩） ----------
   GET /api/public/bids/aid/1 */
CREATE OR ALTER VIEW dbo.vd_bidhistory AS
SELECT B.AuctionID AS aid,
       B.BidID,
       LEFT(M.Account, 1) + '***' + RIGHT(M.Account, 1) AS BidderMask,
       B.Amount,
       B.BidTime,
       CAST(CASE WHEN B.BidID = A.HighestBidID THEN 1 ELSE 0 END AS bit) AS IsHighest
  FROM dbo.Bid B
  JOIN dbo.Auction A ON A.AuctionID = B.AuctionID
  JOIN dbo.Member M  ON M.MemberID = B.BidderID;
GO

/* ---------- 留言（隱藏的留言仍列出並計數，只遮蔽內容） ----------
   GET /api/public/comments/aid/1 */
CREATE OR ALTER VIEW dbo.vd_comment AS
SELECT X.AuctionID AS aid,
       X.CommentID,
       M.DisplayName AS AuthorName,
       CAST(CASE WHEN X.MemberID = I.SellerID THEN 1 ELSE 0 END AS bit) AS IsSeller,
       CASE WHEN X.IsHidden = 1 THEN N'（此留言已被管理員隱藏）' ELSE X.Content END AS Content,
       X.IsHidden,
       X.CreatedAt
  FROM dbo.AuctionComment X
  JOIN dbo.Auction A ON A.AuctionID = X.AuctionID
  JOIN dbo.Item I    ON I.ItemID = A.ItemID
  JOIN dbo.Member M  ON M.MemberID = X.MemberID;
GO

/* ---------- 已審核通過的商品圖片 ----------
   GET /api/public/images/aid/1 */
CREATE OR ALTER VIEW dbo.vd_itemimage AS
SELECT A.AuctionID AS aid, G.ImageID, G.ImageURL, G.SortOrder
  FROM dbo.Auction A
  JOIN dbo.ItemImage G ON G.ItemID = A.ItemID
 WHERE G.ReviewStatus = 'Approved';
GO

/* ---------- 商品規格 ----------
   GET /api/public/specs/aid/1 */
CREATE OR ALTER VIEW dbo.vd_itemspec AS
SELECT A.AuctionID AS aid,
       S.SpecKey,
       D.Name,
       D.DataType,
       D.Unit,
       COALESCE(S.ValueText, CONVERT(nvarchar(30), CAST(S.ValueNum AS float))) AS Value
  FROM dbo.Auction A
  JOIN dbo.ItemSpec S       ON S.ItemID = A.ItemID
  JOIN dbo.SpecDefinition D ON D.SpecKey = S.SpecKey;
GO

/* ---------- 會員信用（成交 / 棄標次數公開） ----------
   GET /api/public/credit/mid/2 */
CREATE OR ALTER VIEW dbo.vd_member_credit AS
SELECT M.MemberID AS mid,
       M.DisplayName,
       M.CreatedAt AS MemberSince,
       (SELECT COUNT(*) FROM dbo.Item I JOIN dbo.Auction A ON A.ItemID = I.ItemID
         WHERE I.SellerID = M.MemberID)                                         AS ListingCount,
       (SELECT COUNT(*) FROM dbo.Deal D JOIN dbo.Auction A ON A.AuctionID = D.AuctionID
                        JOIN dbo.Item I ON I.ItemID = A.ItemID
         WHERE I.SellerID = M.MemberID AND D.Status = 'Completed')              AS SoldCount,
       (SELECT COUNT(*) FROM dbo.Deal D WHERE D.BuyerID = M.MemberID AND D.Status = 'Completed') AS BoughtCount,
       (SELECT COUNT(*) FROM dbo.Deal D WHERE D.BuyerID = M.MemberID AND D.Status = 'Abandoned') AS AbandonCount
  FROM dbo.Member M;
GO

/* ---------- 公開的相容規則清單 ---------- */
CREATE OR ALTER VIEW dbo.vd_compat_rule AS
SELECT R.ItemCategoryID AS cid,
       R.RuleID,
       IC.Name  AS ItemCategory,
       DC.Name  AS DeviceCategory,
       SI.Name  AS ItemSpec,
       R.Operator,
       SD.Name  AS DeviceSpec,
       R.Description
  FROM dbo.CompatibilityRule R
  JOIN dbo.Category IC       ON IC.CategoryID = R.ItemCategoryID
  JOIN dbo.Category DC       ON DC.CategoryID = R.DeviceCategoryID
  JOIN dbo.SpecDefinition SI ON SI.SpecKey = R.ItemSpecKey
  JOIN dbo.SpecDefinition SD ON SD.SpecKey = R.DeviceSpecKey;
GO

/* ---------- 公開的規格同義詞與關鍵字字典（支援依分類層級查詢，cid=0 為全部） ----------
   GET /api/public/synonyms/cid/0 */
CREATE OR ALTER VIEW dbo.vd_spec_synonym AS
SELECT P.CategoryID AS cid,
       S.SynonymID,
       S.SpecKey,
       D.Name AS SpecName,
       S.CanonicalValue,
       S.Keyword,
       S.MatchType
  FROM dbo.SpecSynonym S
  JOIN dbo.SpecDefinition D ON D.SpecKey = S.SpecKey
  LEFT JOIN dbo.Category C  ON C.CategoryID = S.CategoryHintID
  JOIN dbo.Category P       ON (S.CategoryHintID IS NULL AND P.CategoryID = 0)
                            OR (S.CategoryHintID IS NOT NULL AND C.IDPath LIKE P.IDPath + '%');
GO

/* =====================================================================
   以下 vd_my_* 需要登入：API 一律用 JWT 裡的 MemberID 當查詢條件，
   不接受網址傳入的會員編號 → 防止 BOLA（越權讀別人的資料）
   ===================================================================== */

/* ---------- 我刊登的拍賣 ---------- */
CREATE OR ALTER VIEW dbo.vd_my_listing AS
SELECT I.SellerID AS mid,
       A.AuctionID AS aid,
       I.Title,
       A.Status,
       I.IsTest,
       A.BiddingPaused,
       A.StartPrice,
       A.ReservePrice,                     -- 賣家本人看得到自己的底價
       A.CurrentPrice,
       A.BidCount,
       A.EndTime,
       A.ClosedAt,
       D.DealID,
       D.Status AS DealStatus,
       B.DisplayName AS BuyerName,
       (SELECT COUNT(*) FROM dbo.ItemImage G WHERE G.ItemID = I.ItemID AND G.ReviewStatus = 'Pending') AS PendingImages
  FROM dbo.Item I
  JOIN dbo.Auction A ON A.ItemID = I.ItemID
  LEFT JOIN dbo.Deal D   ON D.AuctionID = A.AuctionID
  LEFT JOIN dbo.Member B ON B.MemberID = D.BuyerID;
GO

/* ---------- 我參與出價的拍賣 ---------- */
CREATE OR ALTER VIEW dbo.vd_my_bidding AS
SELECT MB.BidderID AS mid,
       A.AuctionID AS aid,
       I.Title,
       A.Status,
       A.CurrentPrice,
       MB.MyMaxBid,
       MB.MyBidCount,
       CAST(CASE WHEN HB.BidderID = MB.BidderID THEN 1 ELSE 0 END AS bit) AS IsLeading,
       A.EndTime,
       D.DealID,
       D.Status AS DealStatus,
       CAST(CASE WHEN D.BuyerID = MB.BidderID THEN 1 ELSE 0 END AS bit) AS IsWinner
  FROM (SELECT AuctionID, BidderID, MAX(Amount) AS MyMaxBid, COUNT(*) AS MyBidCount
          FROM dbo.Bid
         GROUP BY AuctionID, BidderID) MB
  JOIN dbo.Auction A ON A.AuctionID = MB.AuctionID
  JOIN dbo.Item I    ON I.ItemID = A.ItemID
  LEFT JOIN dbo.Bid HB  ON HB.BidID = A.HighestBidID
  LEFT JOIN dbo.Deal D  ON D.AuctionID = A.AuctionID;
GO

/* ---------- 我的競標失敗 / 被大幅加價超越紀錄 ---------- */
CREATE OR ALTER VIEW dbo.vd_my_bid_failure AS
SELECT F.BidderID AS mid,
       F.FailureID,
       F.AuctionID AS aid,
       I.Title,
       F.AttemptAmount,
       F.CurrentPrice,
       F.MinNextBid,
       F.PrevBidDeltaMs,
       F.PriceJumpAmount,
       F.IsRapidJumpOutbid,
       F.FailReason,
       F.FailedAt
  FROM dbo.BidFailureLog F
  JOIN dbo.Auction A ON A.AuctionID = F.AuctionID
  JOIN dbo.Item I    ON I.ItemID = A.ItemID;
GO

/* ---------- 我的交易紀錄（買方或賣方都看得到） ---------- */
CREATE OR ALTER VIEW dbo.vd_my_deal AS
SELECT D.DealID,
       A.AuctionID AS aid,
       I.Title,
       I.SellerID,
       S.DisplayName AS SellerName,
       D.BuyerID,
       B.DisplayName AS BuyerName,
       D.FinalPrice,
       D.Status,
       D.CreatedAt,
       D.DeadlineAt,
       D.ClosedAt,
       D.AbandonReason
  FROM dbo.Deal D
  JOIN dbo.Auction A ON A.AuctionID = D.AuctionID
  JOIN dbo.Item I    ON I.ItemID = A.ItemID
  JOIN dbo.Member S  ON S.MemberID = I.SellerID
  JOIN dbo.Member B  ON B.MemberID = D.BuyerID;
GO

/* ---------- 我的設備與規格 ---------- */
CREATE OR ALTER VIEW dbo.vd_my_device AS
SELECT D.MemberID AS mid,
       D.DeviceID,
       D.Name,
       D.CategoryID,
       C.Name AS CategoryName,
       (SELECT STRING_AGG(CONCAT(SD.Name, N'=', COALESCE(S.ValueText, CONVERT(nvarchar(30), CAST(S.ValueNum AS float))),
                                 SD.Unit), N'；')
          FROM dbo.DeviceSpec S
          JOIN dbo.SpecDefinition SD ON SD.SpecKey = S.SpecKey
         WHERE S.DeviceID = D.DeviceID) AS SpecSummary,
       D.CreatedAt
  FROM dbo.MemberDevice D
  JOIN dbo.Category C ON C.CategoryID = D.CategoryID;
GO

/* =====================================================================
   管理員用（API 層再檢查 Role = Admin）
   ===================================================================== */
CREATE OR ALTER VIEW dbo.vd_admin_pending_image AS
SELECT G.ImageID, G.ImageURL, A.AuctionID AS aid, I.Title, M.DisplayName AS SellerName, I.CreatedAt
  FROM dbo.ItemImage G
  JOIN dbo.Item I    ON I.ItemID = G.ItemID
  JOIN dbo.Auction A ON A.ItemID = I.ItemID
  JOIN dbo.Member M  ON M.MemberID = I.SellerID
 WHERE G.ReviewStatus = 'Pending';
GO

CREATE OR ALTER VIEW dbo.vd_admin_report AS
SELECT R.ReportID, R.ReportType, R.Status, R.Content, R.CreatedAt,
       R.AuctionID AS aid, I.Title, R.DealID, D.Status AS DealStatus,
       M.DisplayName AS ReporterName, R.Resolution, R.HandledAt
  FROM dbo.Report R
  JOIN dbo.Auction A ON A.AuctionID = R.AuctionID
  JOIN dbo.Item I    ON I.ItemID = A.ItemID
  JOIN dbo.Member M  ON M.MemberID = R.ReporterID
  LEFT JOIN dbo.Deal D ON D.DealID = R.DealID;
GO

CREATE OR ALTER VIEW dbo.vd_admin_auction AS
SELECT A.AuctionID AS aid,
       I.ItemID,
       I.Title,
       C.Name AS CategoryName,
       M.Account AS SellerAccount,
       M.DisplayName AS SellerName,
       A.Status,
       I.IsTest,
       A.BiddingPaused,
       ISNULL(A.CurrentPrice, A.StartPrice) AS Price,
       A.BidCount,
       A.EndTime,
       I.CreatedAt
  FROM dbo.Auction A
  JOIN dbo.Item I     ON I.ItemID = A.ItemID
  JOIN dbo.Category C ON C.CategoryID = I.CategoryID
  JOIN dbo.Member M   ON M.MemberID = I.SellerID
 WHERE A.Status <> 'Cancelled';
GO

PRINT N'02_views.sql 完成';
GO
