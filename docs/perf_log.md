# 競標交易平台效能調優與 800 / 2,000 併發壓測日誌（Before / After Performance Log）

## 1. 測試環境與壓測方法

| 項目 | 規格 / 設定 |
| :--- | :--- |
| 作業系統 | Windows (`win32`, Python 3.12.10, `FastAPI` + `Uvicorn` + `SQLAlchemy 2` + `pyodbc` `ODBC Driver 18 for SQL Server`) |
| 資料庫引擎 | Microsoft SQL Server Express (`localhost\SQLEXPRESS`) |
| 隔離壓測庫 | `AuctionDB_Perf`（與展示庫 `AuctionDB` 完全隔離，測試後不污染 `.env` 與展示資料） |
| 壓測工具 | `Locust 2.48.0`（`FastHttpUser`, `1 Master + 2 Workers`）+ `httpx` 併發截標驗證腳本 |
| 壓測資料規模 | 帳號 `120` 組（`perf_u001`~`perf_u120`，20 Admin + 100 Member + 內建 5 Demo 帳號）、總拍賣 `1,217` 筆（包含 `1,160` 筆公開進行中、`10` 筆熱門標的 `hot_aids`、`10` 筆暫停競標 `paused_aids`、`20` 筆僅 Admin 可見測試品 `test_aids`、既有 Demo `14` 筆、截標壓測 `3` 筆）、總出價 `6,620` 筆、總留言 `3,166` 筆 |
| 階梯加壓設計（StepLoadShape） | `0–15s`: `200 VUs`（`40/s`） → `15–30s`: `500 VUs`（`60/s`） → `30–90s`: `800 VUs`（`60/s`），總長 `90` 秒 |
| 流量權重分配 | `PublicBrowserUser` **65%**（清單/分類樹/單筆詳情/出價紀錄/留言/規格/圖片）、`CompatCheckerUser` **20%**（自訂相容檢查/規則/同義詞）、`ActiveBidderUser` **12%**（熱門/一般競標、留言、暫停拒絕、我的出價）、`AuthAndAdminUser` **3%**（`/auth/me`、`/admin/auctions`、`/me/listings`、`/auth/login`） |

---

## 2. 截標底線與延標併發審計（Baseline）

透過 `perf/test_deadline_concurrency.py` 以真實 HTTP 併發驗證 3 項極端邊界情境，再以 `sp_VerifyPerfInvariants` 與匿名／一般會員 API 隔離檢查稽核整體資料庫：

| 情境 | 設計條件與併發強度 | 實測結果 | 關鍵一致性檢查 |
| :--- | :--- | :--- | :--- |
| **D1：防狙擊延標上限 + 硬截標競爭** | `extend_window=2s, extend_sec=3s, max_extend=2`，60 路出價 + 8 路同時呼叫 `/close`（含延標期間提早關閉測試） | **PASS**（`aid=1215`，成交 `Sold`，`accepted_bids=204`，`extend_count=2`，`28,200` 元，得標者 `MemberID=20`） | `EndTime > OriginalEndTime`、`LateBids=0`、`BidCount==ActualBidRows`、`DealFinalPrice==TopAmount==CurrentPrice`、`DealBuyerID==TopBidderID` |
| **D2：有出價但未達底價** | `ReservePrice=5000`，20 路出價（最高 `<= 3000`）+ 6 路 `/close` 同時競爭 | **PASS**（`aid=1216`，`Unsold`，`bid_count=14`，最高 `2,900` 元） | `DealID IS NULL`、`LateBids=0`、`BidCount==ActualBidRows` |
| **D3：延標視窗內跨越底價** | `ReservePrice=2000, max_extend=1`，先在延標視窗出價 `1,200` 觸發延標後，20 路出價衝過底價 + 6 路 `/close` 競爭 | **PASS**（`aid=1217`，`Sold`，`extend_count=1`，`4,000` 元，得標者 `MemberID=21`） | `DealID IS NOT NULL`、`DealBuyerID==TopBidderID`、`LateBids=0` |

### 壓測後全景不變量稽核（`sp_VerifyPerfInvariants` + 測試品隔離）
- `BidCountMismatch = 0`（所有拍賣統計出價數與 `Bid` 明細一致）
- `PriceMismatch = 0`（所有拍賣 `CurrentPrice` 與 `MAX(Bid.Amount)` 一致）
- `DuplicateAmount = 0`（同一拍賣無同金額重複出價）
- `LateBidAfterEndOrClose = 0`（無任何超過 `EndTime` 或 `ClosedAt` 的逾期得標／出價）
- `SoldDealMismatch = 0`、`DealOnNonSoldAuction = 0`（`Deal` 1:1 對應最高合法出價）
- `BidWhilePausedViolations = 0`、`isolation_failures = []`（非 Admin 完全看不到 `IsTest=1` 且無法存取測試品明細）

---

## 3. Phase 1：Baseline（調優前 Before）800 併發壓測數據

- **Git Tag**：`perf-baseline`
- **應用設定**：單一 Uvicorn worker（`workers=1`）、SQLAlchemy `pool_size=10, max_overflow=20, pool_pre_ping=True`、每筆 `/api/` 請求同步寫入 `log.info`、無 TTL 快取、尚未補齊高頻查詢複合覆蓋索引。

### 3.1 整體指標（Aggregated）

| 指標 | Baseline 數值 |
| :--- | ---: |
| 總請求數（Requests） | `8,179` |
| 失敗數（Failures / %） | `0` (`0.00%`) |
| 總吞吐量（RPS） | `89.68 req/s` |
| 平均回應時間（Avg） | `5,369.05 ms` |
| 中位數（P50） | `6,900 ms` |
| P95 延遲 | `8,400 ms` |
| P99 延遲 | `9,000 ms` |
| 最大延遲（Max） | `12,889.67 ms` |

### 3.2 主要端點明細（Baseline）

| Method | Endpoint | Requests | Fails | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auctionlist/cid/0` | 1,099 | 0 | 12.05 | 6,412.46 | 8,100 | 8,900 | 9,200 | 9,331.19 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 662 | 0 | 7.26 | 5,819.23 | 7,200 | 8,700 | 9,100 | 9,286.92 |
| `GET` | `/api/public/auction/aid/[aid]` | 1,281 | 0 | 14.05 | 4,986.04 | 6,800 | 7,700 | 7,900 | 8,050.15 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 1,165 | 0 | 12.77 | 5,200.51 | 6,900 | 7,800 | 8,000 | 8,143.78 |
| `GET` | `/api/public/bids/aid/[aid]` | 609 | 0 | 6.68 | 5,127.55 | 6,800 | 7,800 | 7,900 | 8,093.35 |
| `GET` | `/api/public/specs/aid/[aid]` | 440 | 0 | 4.82 | 5,091.57 | 6,800 | 7,800 | 7,900 | 7,959.35 |
| `GET` | `/api/public/categorytree/rootid/0` | 436 | 0 | 4.78 | 5,083.24 | 6,800 | 7,700 | 7,900 | 8,014.19 |
| `GET` | `/api/public/comments/aid/[aid]` | 412 | 0 | 4.52 | 4,962.36 | 6,800 | 7,700 | 7,900 | 8,168.20 |
| `GET` | `/api/public/images/aid/[aid]` | 411 | 0 | 4.51 | 5,182.05 | 6,900 | 7,700 | 7,900 | 8,012.02 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 327 | 0 | 3.59 | 4,970.50 | 6,800 | 7,700 | 7,800 | 7,891.30 |
| `POST` | `/api/auctions/[hot]/bids` | 283 | 0 | 3.10 | 5,244.58 | 7,000 | 7,900 | 8,300 | 8,385.71 |
| `POST` | `/api/auctions/[open]/bids` | 275 | 0 | 3.02 | 5,286.58 | 7,000 | 8,100 | 8,300 | 8,655.57 |
| `GET` | `/api/public/synonyms/cid/0` | 195 | 0 | 2.14 | 5,247.50 | 7,200 | 8,100 | 8,400 | 8,464.80 |
| `POST` | `/api/auctions/[aid]/comments` | 153 | 0 | 1.68 | 5,310.22 | 7,000 | 7,900 | 8,200 | 8,244.13 |
| `GET` | `/api/me/bids` | 145 | 0 | 1.59 | 5,351.30 | 7,200 | 8,100 | 8,300 | 8,563.98 |
| `GET` | `/api/auth/me` | 108 | 0 | 1.18 | 4,984.27 | 5,900 | 7,900 | 8,000 | 8,020.42 |
| `POST` | `/api/auctions/[paused]/bids` | 82 | 0 | 0.90 | 5,354.31 | 6,900 | 7,700 | 8,084 | 8,084.30 |
| `GET` | `/api/admin/auctions` | 41 | 0 | 0.45 | 9,647.33 | 11,000 | 12,889 | 12,889 | 12,889.67 |
| `GET` | `/api/me/listings` | 41 | 0 | 0.45 | 5,296.38 | 7,300 | 8,000 | 8,082 | 8,082.37 |
| `POST` | `/api/auth/login` | 14 | 0 | 0.15 | 3,535.03 | 4,100 | 5,197 | 5,197 | 5,197.92 |

### 3.3 Baseline 瓶頸診斷（由實測數據推論）

1. **連線池與單一 Uvicorn Worker 排隊效應（所有端點 P50 ≈ 6.8–7.3s）**：
   即使查詢本身極輕量的 `/api/public/categorytree/rootid/0` 與 `/api/auth/me`，P50 仍達 `6,800 ms` 與 `5,900 ms`。依據 Little's Law（89.68 × 5.369 ≈ 482 個並行請求排隊），主要受限於單一 Uvicorn worker 的同步阻塞執行緒池（40 threads）與 SQLAlchemy 僅 `pool_size=10 + max_overflow=20`（30 條 DB 連線）加上每條連線借出皆執行 `pool_pre_ping=True` 額外往返，造成所有請求在事件迴圈與連線池前嚴重排隊。
2. **`vd_auctionlist` 與 `vd_admin_auction` 缺少複合覆蓋索引**：
   `/api/public/auctionlist/cid/0` 平均延遲高達 `6,412 ms`、`/api/admin/auctions` 高達 `9,647 ms`（P95 `12,889 ms`）。`ItemImage`、`Item` 與 `Auction` 缺少覆蓋索引，且 `vd_auctionlist` 針對 `ItemImage`（審核圖片）與 `AuctionComment` 的相關子查詢與 `CASE WHEN Status = 'Active'` 排序在 1,217 筆商品規模下持續掃描資料表。
3. **`sp_CheckCompatibilityCustom` 迴圈重複呼叫純量 UDF**：
   在 `@tokens` 配對段落 `(ii)`、`(ii-b)` 與 `(iii)` 中於 `EXISTS` 子查詢內反覆呼叫 `dbo.fn_CompactSpecToken(T.Tok)`（以及 `explicitCatKw` 內的 `dbo.fn_NormalizeSpecToken(v.Keyword)`），在 800 併發下消耗大量 SQL Server CPU；同時缺乏 `SpecSynonym` 覆蓋索引。
4. **重複讀取未快取**：
   靜態分類樹（`categorytree`）、分類規格（`categoryspec`）、相容規則（`compatrules`）、同義詞表（`synonyms`）、高頻 JWT 會員查驗（`sp_GetMemberByID`）及相同條件的自訂相容查詢皆每次穿透至資料庫。

---

## 4. Phase 2：調優方案與 After（調優後）800 併發實測比較

### 4.1 調優項目總覽
- **SQL Server 覆蓋／過濾索引（`sql/01_tables.sql`）**：
  - `IX_Item_Category_IsTest`（`CategoryID, IsTest` INCLUDE `SellerID, Title, ItemCondition`）
  - `IX_ItemImage_Item_Review`（`ItemID, ReviewStatus, SortOrder, ImageID` INCLUDE `ImageURL`）
  - `IX_Auction_ItemID`（`ItemID` INCLUDE `Status, BiddingPaused, StartPrice, CurrentPrice, BidCount, StartTime, EndTime, ExtendCount`）
  - `IX_Auction_Status_Paused_EndTime`（`Status, BiddingPaused, EndTime` INCLUDE `ItemID, StartPrice, CurrentPrice, BidCount, StartTime, ExtendCount`）
  - `IX_SpecSynonym_SpecKey_Cover` 與過濾索引 `IX_SpecSynonym_CatHint_Cover`
  > 註：光是補齊上述索引，重灌 1,200 筆壓測資料（`perf/seed_perf_db.py`）總時間即由調優前 `37s` 縮短為 `22s–25s`。
- **T-SQL 預計算去重（`sql/03_procedures.sql` `sp_CheckCompatibilityCustom`）**：
  - `@tokens` 表變數預先計算一次 `CompactTok = dbo.fn_CompactSpecToken(Tok)`，消除 `(ii)`、`(ii-b)`、`(iii)` 三處 `EXISTS` 迴圈內的重複純量函式呼叫，並移除 `explicitCatKw` 對常數 ASCII 關鍵字重複呼叫 `dbo.fn_NormalizeSpecToken`。
- **多進程橫向擴展與連線池／日誌調校（`app/core/config.py`, `app/core/db.py`, `app/main.py`）**：
  - 以 `uvicorn --workers 4` 分散同步 ODBC 阻塞與 Python GIL。
  - 連線池改由環境變數控制：`DB_POOL_SIZE=15`、`DB_MAX_OVERFLOW=25`、`DB_POOL_PRE_PING=False`、`DB_POOL_RECYCLE_SEC=1800`，避免每次借出連線額外 `SELECT 1` 往返。
  - 新增 `ENABLE_REQUEST_LOG=false` 關閉高併發 `/api/` 每筆同步 I/O log；新增 `ENABLE_CLOSE_JOB=false` 避免 4 個 worker 進程同時重複輪詢 `sp_CloseExpiredAuctions` 造成無謂鎖競爭（正式環境建議由單一獨立排程進程或 `workers=1` 節點負責過期批次結標，其餘 API workers 設定 `ENABLE_CLOSE_JOB=false`）。
- **分層短效執行緒安全 TTL 快取與主動失效（`app/core/cache.py` + Routers）**：
  - `public.py`：僅對靜態參考端點（`category`、`categorytree`、`categoryspec`、`compatrules`、`synonyms`）啟用 `60s` `TTLCache`；即時動態端點（`auctionlist`、`auction`、`bids`、`comments`、`images`、`specs`、`credit`）**維持不快取**，確保即時競標價格與狀態正確。另在 `auctionlist` 明確指定 `status` 且排序為預設／`ending`／`ending_soon` 時簡化 `ORDER BY EndTime`。
  - `security.py`：針對 JWT 查驗的 `sp_GetMemberByID` 加入 `5s` `TTLCache`，並於 `admin.py` 停權／復權與角色異動時主動 `invalidate_member_cache`。
  - `auctions.py`：針對 `POST /api/auctions/{aid}/compatibility/custom` 唯讀演算加入 `30s` `TTLCache`（僅快取成功回應，不快取例外），並於 `admin.py` 切換 `bidding-pause` / `is_test` 時主動 `invalidate_compat_cache(aid)`。

### 4.2 After 截標併發與一致性審計
- **D1 (`aid=1215`)**：**PASS** — `accepted_bids=235`（調優前 204）、`extend_count=2`、`final_price=32,300`、`winner_member_id=17`、`late_bids=0`
- **D2 (`aid=1216`)**：**PASS** — `Unsold`、`bid_count=8`、`top_amount=2,000`（`< ReservePrice=5,000`）、`late_bids=0`
- **D3 (`aid=1217`)**：**PASS** — `Sold`、`extend_count=1`、`final_price=3,800`、`winner_member_id=18`、`late_bids=0`
- **全景不變量（`sp_VerifyPerfInvariants` + 測試品隔離）**：
  - 資料總量：`TotalAuctions=1,217`、`TotalBids=7,558`、`TotalDeals=4`、`TotalComments=3,519`
  - 7 項一致性和違規計數器**全數為 `0`**：`BidCountMismatch=0`、`PriceMismatch=0`、`DuplicateAmount=0`、`LateBidAfterEndOrClose=0`、`SoldDealMismatch=0`、`DealOnNonSoldAuction=0`、`BidWhilePausedViolations=0`
  - `isolation_failures = []`

### 4.3 Before vs After 整體效能比較（800 VUs, 90s）

- **After Git Tag**：`perf-after`（設定：`workers=4, pool_size=15, max_overflow=25, pre_ping=False, ENABLE_REQUEST_LOG=false, ENABLE_CLOSE_JOB=false, ENABLE_TTL_CACHE=true`）

| 整體指標 | Before (`perf-baseline`) | After (`perf-after`) | 改善幅度 |
| :--- | ---: | ---: | ---: |
| 總請求數（Requests） | `8,179` | `27,274` | **+233.46% (`3.33×`)** |
| 失敗率（Failures / %） | `0` (`0.00%`) | `0` (`0.00%`) | 維持 **0.00%** |
| 總吞吐量（RPS） | `89.68 req/s` | `306.05 req/s` | **+241.27% (`3.41×`)** |
| 平均延遲（Avg） | `5,369.05 ms` | `677.84 ms` | **-87.38% (`7.92×` 加速)** |
| 中位數延遲（P50） | `6,900 ms` | `570 ms` | **-91.74% (`12.11×` 加速)** |
| P95 延遲 | `8,400 ms` | `2,000 ms` | **-76.19% (`4.20×` 加速)** |
| P99 延遲 | `9,000 ms` | `2,600 ms` | **-71.11% (`3.46×` 加速)** |
| 最大延遲（Max） | `12,889.67 ms` | `4,357.80 ms` | **-66.19%** |

### 4.4 Before vs After 主要端點明細比較

| Method | Endpoint | Before P50 (ms) | After P50 (ms) | P50 降幅 | Before P95 (ms) | After P95 (ms) | Before RPS | After RPS | After Avg (ms) | Fails |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auctionlist/cid/0` | 8,100 | 1,500 | -81.48% | 8,900 | 2,500 | 12.05 | 40.92 | 1,360.14 | 0 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 7,200 | 1,000 | -86.11% | 8,700 | 2,100 | 7.26 | 25.74 | 1,002.52 | 0 |
| `GET` | `/api/public/auction/aid/[aid]` | 6,800 | 440 | -93.53% | 7,700 | 1,000 | 14.05 | 49.00 | 433.38 | 0 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 6,900 | 770 | -88.84% | 7,800 | 2,500 | 12.77 | 41.44 | 907.35 | 0 |
| `GET` | `/api/public/bids/aid/[aid]` | 6,800 | 500 | -92.65% | 7,800 | 1,100 | 6.68 | 24.15 | 479.85 | 0 |
| `GET` | `/api/public/specs/aid/[aid]` | 6,800 | 500 | -92.65% | 7,800 | 1,100 | 4.82 | 16.81 | 483.63 | 0 |
| `GET` | `/api/public/images/aid/[aid]` | 6,900 | 470 | -93.19% | 7,700 | 1,000 | 4.51 | 16.73 | 461.47 | 0 |
| `GET` | `/api/public/comments/aid/[aid]` | 6,800 | 490 | -92.79% | 7,700 | 1,100 | 4.52 | 16.53 | 478.72 | 0 |
| `GET` | `/api/public/categorytree/rootid/0` | 6,800 | 310 | -95.44% | 7,700 | 900 | 4.78 | 16.53 | 335.82 | 0 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 6,800 | 290 | -95.74% | 7,700 | 830 | 3.59 | 11.84 | 317.69 | 0 |
| `GET` | `/api/public/synonyms/cid/0` | 7,200 | 330 | -95.42% | 8,100 | 880 | 2.14 | 5.57 | 339.02 | 0 |
| `POST` | `/api/auctions/[hot]/bids` | 7,000 | 450 | -93.57% | 7,900 | 990 | 3.10 | 10.19 | 440.14 | 0 |
| `POST` | `/api/auctions/[open]/bids` | 7,000 | 450 | -93.57% | 8,100 | 1,100 | 3.02 | 10.40 | 451.44 | 0 |
| `POST` | `/api/auctions/[paused]/bids` | 6,900 | 460 | -93.33% | 7,700 | 1,100 | 0.90 | 2.40 | 431.98 | 0 |
| `POST` | `/api/auctions/[aid]/comments` | 7,000 | 500 | -92.86% | 7,900 | 1,100 | 1.68 | 5.68 | 482.84 | 0 |
| `GET` | `/api/me/bids` | 7,200 | 600 | -91.67% | 8,100 | 1,200 | 1.59 | 5.61 | 582.54 | 0 |
| `GET` | `/api/me/listings` | 7,300 | 700 | -90.41% | 8,000 | 1,200 | 0.45 | 1.01 | 644.18 | 0 |
| `GET` | `/api/auth/me` | 5,900 | 370 | -93.73% | 7,900 | 900 | 1.18 | 3.22 | 374.64 | 0 |
| `GET` | `/api/admin/auctions` | 11,000 | 1,300 | -88.18% | 12,889 | 2,400 | 0.45 | 1.78 | 1,172.23 | 0 |
| `POST` | `/api/auth/login` | 4,100 | 940 | -77.07% | 5,197 | 1,200 | 0.15 | 0.49 | 854.09 | 0 |

---

## 5. Phase 3：2,000 VUs（最高同時併發 500）與毫秒級大幅跳價失標機制實測

- **Git Tag**：`perf-2000vu`

### 5.1 新功能與 2,000-VU 擴展架構調優

1. **毫秒級大幅跳價失標追蹤、即時通知與結構化 409 回應**：
   - **`dbo.BidFailureLog`（`sql/01_tables.sql`）與 `vd_my_bid_failure`（`sql/02_views.sql`）**：完整持久化每次被超越／低於最低門檻的失敗出價（`AttemptAmount`、`CurrentPrice`、`MinNextBid`、`PrevBidDeltaMs`、`PriceJumpAmount`、`IsRapidJumpOutbid`、`FailReason`、`FailedAt`），並透過複合索引 `IX_BidFailureLog_Auction_Bidder` 與 `IX_BidFailureLog_Bidder_Time` 支援高併發寫入與帳號查詢；新增端點 `GET /api/me/bid-failures`。
   - **`sp_PlaceBid`（`sql/03_procedures.sql`）**：於 `UPDLOCK, HOLDLOCK` 鎖定拍賣後偵測 `@Amount < @MinBid` 時，計算與上一筆最高標的時間差 `@PrevBidDeltaMs` 及近 2 秒視窗跳漲幅 `@PriceJumpAmount`，當 `@PrevBidDeltaMs <= 2000` 且符合大幅跳價條件（`>= Increment * 5`、`>= 20%` 或落差 `>= Increment * 5`）時標記 `IsRapidJumpOutbid = 1`，寫入 `BidFailureLog` 與 `AuditLog` (`PlaceBidFailed`) 並提交，回傳 `Accepted = 0` 與最新拍賣價格狀態。
   - **後端與前端即時警示（`app/core/errors.py`, `app/routers/auctions.py`, `web/app.js`, `web/style.css`）**：`AppError` 支援附帶結構化 `data`，`POST /api/auctions/{aid}/bids` 被超越時回傳 HTTP `409`（`code = OUTBID_RAPID_JUMP` 或 `OUTBID`、`bid_failed = true`、`user_failure_count`、`prev_bid_delta_ms`、`price_jump_amount`、`latest_auction`）；Web UI 收到後即時更新畫面 `#detailPrice`、`#detailMinNextBid`、`#detailBidCount`，觸發價格閃爍特效 `.price-flash` 與警示橫幅 `#bidAlertBanner` 提醒使用者本次競標失敗一次。
2. **2,000-VU 資料庫與應用層進一步優化**：
   - **反正規化與覆蓋索引**：於 `dbo.Auction` 新增 `CommentCount` 欄位與 `sp_AddComment` 交易式遞增（消除 `vd_auctionlist` 與 `vd_auction` 每次查詢對 `AuctionComment` 的相關子查詢）；新增過濾覆蓋索引 `IX_ItemImage_Approved_Cover` 及 `IX_Bid_Auction_BidTime`。
   - **相容性演算法單次掃描**：將 `sp_CheckCompatibilityCustom` 對 `dbo.SpecSynonym` 的 3 次全表掃描整併為單次 `@allSynHits` 物化掃描。
   - **執行緒池、連線池與 Windows 多進程 L4 TCP 負載平衡**：預設調高至 `DB_POOL_SIZE=20`、`DB_MAX_OVERFLOW=30`、`DB_POOL_TIMEOUT=60`、`ANYIO_THREAD_LIMIT=100`；針對 Windows Uvicorn `--workers > 1` 共享偵聽 socket 易發生 `accept()` 阻塞的問題，改為啟動 `6` 個獨立單工 Uvicorn workers（埠 `8011..8016`，`--backlog 2048 --timeout-keep-alive 120`，並在壓測前預熱每埠 ODBC 連線池），前方由純 `asyncio` 編寫的 [tcp_lb.py](../perf/tcp_lb.py)（`127.0.0.1:8010`，`backlog=2048`，`TCP_NODELAY=1`）輪詢轉發。
   - **嚴格 500 同時併發上限控制（`perf/locustfile.py`）**：階梯加壓 `0–15s: 500 VUs (100/s)` → `15–30s: 1,200 VUs (150/s)` → `30–90s: 2,000 VUs (200/s)`；`1 Master + 4 Locust Workers` 各以 `BoundedSemaphore(125)` 與共享 `HTTPClientPool(concurrency=125)` 將全域同時在途 HTTP 請求與 Keep-Alive TCP 連線總數嚴格鎖定在 **`<= 500`**（實測 4 個 workers 尖峰皆為 `125/125`，合計 **`500/500`**），且 `ActiveBidderUser` 包含 `15%` 刻意大幅跳價（`+500 / +1000 / +2000`）搶標流量。

### 5.2 D1–D4 截標與 500 路同步大幅跳價併發驗證

| 情境 | 設計條件與併發強度 | 實測結果 | 關鍵一致性檢查 |
| :--- | :--- | :--- | :--- |
| **D1：防狙擊延標上限 + 硬截標競爭** | `extend_window=2s, extend_sec=3s, max_extend=2`，60 路出價 + 8 路 `/close` 同時競爭 | **PASS**（`aid=1215`，成交 `Sold`，`accepted_bids=126`，`extend_count=2`，`14,800` 元，得標者 `MemberID=19`） | `EndTime > OriginalEndTime`、`LateBids=0`、`BidCount==ActualBidRows`、`DealBuyerID==TopBidderID` |
| **D2：有出價但未達底價** | `ReservePrice=5000`（視窗 `4000 ms`），20 路出價（最高 `<= 3000`）+ 6 路 `/close` 競爭 | **PASS**（`aid=1216`，`Unsold`，`bid_count=17`，最高 `3,000` 元） | `DealID IS NULL`、`LateBids=0`、`BidCount==ActualBidRows` |
| **D3：延標視窗內跨越底價** | `ReservePrice=2000, extend_window=3s, extend_sec=4s, max_extend=1`，先在延標視窗出價 `1,200` 觸發延標後，20 路衝過底價 + 6 路 `/close` | **PASS**（`aid=1217`，`Sold`，`extend_count=1`，`4,000` 元，得標者 `MemberID=14`） | `DealID IS NOT NULL`、`DealBuyerID==TopBidderID`、`LateBids=0` |
| **D4a：毫秒級大幅跳價失標驗證** | `1,000` → 大幅跳漲 `+5,000` 至 `6,000` 後，另一位使用者立即以舊價 `1,100` 下標 | **PASS**（`aid=1218`，相隔 **`14 ms`** 遭擋回傳 `409 OUTBID_RAPID_JUMP`，最新 `CurrentPrice=6,000`、`MinNextBid=6,100`、`user_failure_count=1`） | `/api/me/bid-failures` 查得對應 `FailureID`，隨後以 `6,100` 出價成功 (`201`) |
| **D4b：500 路同時非同步跳價搶標風暴** | 價格跳升至 `20,000` 後瞬間同時送出 `500` 路非同步 `httpx` 出價（495 路低價 + 5 路高價 `20,200~21,000`） | **PASS**（**`3`** 路合法高價依序成交 `201`，最終 `21,000`；**`497`** 路拒收 `409`，其中 **`50`** 筆標記為 `IsRapidJumpOutbid=1`） | 交易時間差 `min=0 ms` / `median=14,084 ms` / `max=14,392 ms`；DB `FailureLogCount=498`（D4a `1` + D4b `497`）1:1 完全吻合 |

#### 壓測後全景不變量稽核（`sp_VerifyPerfInvariants` + 測試品隔離）
- **資料與失標記錄總量**：`TotalAuctions=1,218`（`Active=1,211`, `Sold=4`, `Unsold=3`）、`TotalBids=7,073`、`TotalDeals=4`、`TotalComments=3,395`、`TotalBidFailures=1,276`（其中 `RapidJumpOutbidFailures=257`）、`ExtendedAuctions=2`、`MaxExtendObserved=2`
- **8 項一致性與違規計數器全為 `0`**：`BidCountMismatch=0`、`CommentCountMismatch=0`、`PriceMismatch=0`、`DuplicateAmount=0`、`LateBidAfterEndOrClose=0`、`SoldDealMismatch=0`、`DealOnNonSoldAuction=0`、`BidWhilePausedViolations=0`
- **`isolation_failures = []`**（匿名與一般會員完全無法檢視或操作 `IsTest=1` 測試商品）

### 5.3 三階段整體效能對照（800 VUs Baseline vs After vs 2,000 VUs / 500 同時併發）

| 整體指標 | Phase 1 Baseline (`perf-baseline`, 800 VUs) | Phase 2 After (`perf-after`, 800 VUs) | Phase 3 (`perf-2000vu`, 2,000 VUs / 上限 500 同時併發) |
| :--- | ---: | ---: | ---: |
| 伺服器拓樸 | `1` Uvicorn worker | `4` Uvicorn workers | `6` 獨立單工 Uvicorn (`8011..8016`) + `tcp_lb` (`8010`) |
| Locust 加壓配置 | `2 Workers`, max `800` VUs | `2 Workers`, max `800` VUs | `4 Workers`, max `2,000` VUs（實測峰值併發 `125×4 = 500`） |
| 總請求數（Requests） | `8,179` | `27,274` | `22,968` |
| 失敗數（Failures / %） | `0` (`0.00%`) | `0` (`0.00%`) | **`0` (`0.00%`)** |
| 總吞吐量（RPS） | `89.68 req/s` | `306.05 req/s` | **`255.80 req/s`**（仍為 Baseline 之 `2.85×`） |
| 平均延遲（Avg） | `5,369.05 ms` | `677.84 ms` | `1,594.53 ms`（較 Baseline 降 `-70.30%`） |
| 中位數延遲（P50） | `6,900 ms` | `570 ms` | `1,500 ms`（較 Baseline 降 `-78.26%`） |
| P95 延遲 | `8,400 ms` | `2,000 ms` | `4,000 ms`（較 Baseline 降 `-52.38%`） |
| P99 延遲 | `9,000 ms` | `2,600 ms` | `5,000 ms`（較 Baseline 降 `-44.44%`） |
| 最大延遲（Max） | `12,889.67 ms` | `4,357.80 ms` | `10,167.80 ms` |

> 說明：Phase 3 在 **2.5 倍虛擬使用者數（2,000 VUs）**、**500 同時在途併發滿載（4×125/125）** 且 `ActiveBidderUser` 持續執行大幅跳價與 `BidFailureLog` 寫入下，仍維持 **0 失敗（0.00%）** 與零一致性違規；`255.80 req/s` 反映在 500 請求同時競爭 SQL Server Express 與 6 個 Python/ODBC 進程下的飽和排隊均衡點（約為 `500 / 1.595s` 之 Little's Law 預期容量）。

### 5.4 Phase 3（2,000 VUs / 500 同時併發）端點明細表

| Method | Endpoint | Requests | Fails | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auctionlist/cid/0` | 2,991 | 0 | 33.31 | 2,861.01 | 3,400 | 5,000 | 5,600 | 10,167.80 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 1,837 | 0 | 20.46 | 2,292.29 | 2,700 | 4,400 | 5,300 | 8,156.34 |
| `GET` | `/api/public/auction/aid/[aid]` | 3,767 | 0 | 41.95 | 1,148.24 | 1,300 | 2,100 | 2,600 | 7,599.36 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 3,157 | 0 | 35.16 | 1,592.44 | 1,800 | 2,600 | 3,500 | 8,637.43 |
| `GET` | `/api/public/bids/aid/[aid]` | 1,836 | 0 | 20.45 | 1,201.67 | 1,300 | 2,100 | 2,800 | 5,804.46 |
| `GET` | `/api/public/specs/aid/[aid]` | 1,219 | 0 | 13.58 | 1,221.09 | 1,300 | 2,200 | 3,300 | 6,795.01 |
| `GET` | `/api/public/categorytree/rootid/0` | 1,245 | 0 | 13.87 | 1,106.28 | 1,200 | 2,100 | 2,700 | 6,322.62 |
| `GET` | `/api/public/comments/aid/[aid]` | 1,211 | 0 | 13.49 | 1,191.03 | 1,300 | 2,100 | 3,400 | 7,256.23 |
| `GET` | `/api/public/images/aid/[aid]` | 1,196 | 0 | 13.32 | 1,160.68 | 1,300 | 2,100 | 2,400 | 2,644.04 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 947 | 0 | 10.55 | 1,163.61 | 1,200 | 2,000 | 2,400 | 7,799.64 |
| `POST` | `/api/auctions/[hot]/bids` | 795 | 0 | 8.85 | 1,515.92 | 1,600 | 2,600 | 6,600 | 7,829.20 |
| `POST` | `/api/auctions/[open]/bids` | 786 | 0 | 8.75 | 1,509.46 | 1,700 | 2,500 | 3,000 | 6,661.39 |
| `GET` | `/api/public/synonyms/cid/0` | 444 | 0 | 4.94 | 1,197.97 | 1,300 | 2,200 | 5,800 | 6,799.25 |
| `POST` | `/api/auctions/[aid]/comments` | 378 | 0 | 4.21 | 1,459.51 | 1,600 | 2,600 | 6,300 | 6,811.65 |
| `GET` | `/api/me/bids` | 419 | 0 | 4.67 | 1,686.32 | 1,900 | 2,600 | 3,100 | 7,039.65 |
| `GET` | `/api/auth/me` | 313 | 0 | 3.49 | 1,209.75 | 1,300 | 2,000 | 2,400 | 6,702.45 |
| `POST` | `/api/auctions/[paused]/bids` | 170 | 0 | 1.89 | 1,507.95 | 1,600 | 2,500 | 5,900 | 6,278.65 |
| `GET` | `/api/admin/auctions` | 122 | 0 | 1.36 | 3,199.27 | 3,600 | 4,900 | 5,200 | 8,605.16 |
| `GET` | `/api/me/listings` | 90 | 0 | 1.00 | 1,766.48 | 2,000 | 2,600 | 6,100 | 6,114.56 |
| `POST` | `/api/auth/login` | 45 | 0 | 0.50 | 2,925.55 | 3,400 | 3,900 | 3,984 | 3,984.26 |

### 5.5 2,000-VU 擴展過程排錯與調校紀錄

1. **Windows `uvicorn --workers > 1` 跨進程 `accept()` 阻塞（觸發 `httpx.ReadTimeout`）**：Windows 缺乏 `SO_REUSEPORT`，Uvicorn 多進程共享重複的 socket handle 導致 4–6 workers 下個別工作進程卡死；改由 `run_benchmark.py` 在 Windows 自動切換為 `multi_port_tcp_lb` 啟動 `6` 個獨立單工 Uvicorn 進程（`8011..8016`）並於前置 [tcp_lb.py](../perf/tcp_lb.py) 進行 L4 輪詢分流後徹底消除，且 D4b 500 併發最大回應時間由單 worker 約 11 秒縮短為約 4.7 秒（多核與獨立 pool 併發能力顯著提升）。
2. **Locust 2,000 獨立 client sockets 與 5s Keep-Alive 觸發 `WinError 10061` / `HTTPConnectionClosed`**：即使已用 `BoundedSemaphore(125)` 將在途請求限制在 500，預設每個 `FastHttpUser` 實例仍各建一個獨立連線池，導致 2,000 VU 加壓時打開 2,000 條連向 `127.0.0.1:8010` 的 TCP 連線（轉發器內合計 4,000 條）塞爆 Windows loopback backlog，且 Uvicorn 預設 `5s` Keep-Alive 逾時使 `POST` 在複用半閉合連線時發生 `HTTPConnectionClosed`。在 `CappedFastHttpUser` 改為每個 Locust worker 共享有界 `HTTPClientPool(concurrency=125)`（4 workers 合計上限嚴格 500 TCP 連線），搭配 Uvicorn `--backlog 2048 --timeout-keep-alive 120` 與啟動期對每埠預熱 ODBC 連線池後，達成 2,000 VU 全程 **0 失敗**。

### 5.6 Phase 3 深度優化實測（`perf-2000vu-opt`，2,000 VUs / 500 同時併發全面超越 Phase 2）

- **Git Tag**：`perf-2000vu-opt`

#### 瓶頸剖析發現（針對 `AuctionDB_Perf` 實測定位）
1. **`sp_CheckCompatibilityCustom` 耗用大量 SQL Express 4 核心 CPU**：剖析實測每次 DB 呼叫需 **`88.05–95.26 ms`**（首編譯 `984.9 ms`）；由於先前快取以 `aid` 當 key（1,160 筆拍賣分佈於 6 個 workers 造成高快取未命中率），在 `35.16 req/s` 下單靠該預存程序就佔滿 SQL Server Express 約 **3 顆邏輯核心**，導致其他所有端點（含無鎖讀取、出價）在 DB 端排隊至 1 秒以上。
2. **`vd_auctionlist`（佔 21% 流量）查詢與 `jsonable_encoder` 雙重負擔**：SQL 執行 `12.87–14.42 ms`，加上 `200` 筆列清單（約 `75.5 KB`）經由 FastAPI `jsonable_encoder` 轉換耗時 **`4.94–5.51 ms`**（繞過後直接 `json.dumps` 僅 **`0.49–0.51 ms`**），加劇 Python GIL 競爭。
3. **同步 `def` 路由與驗證依賴強制全流量進入 `anyio` Threadpool**：原本 `read_public`、`get_optional_member`、`get_current_member`、`me` 與 `check_compatibility_custom` 皆為同步 `def`，即便是 `0.05 ms` 的記憶體 TTL 快取命中也必須排隊等待 `anyio` threadpool，導致快取端點 P50 仍高達 `1,200 ms`。
4. **子資料端點（`bids`/`comments`/`images`/`specs`，佔 23.8% 流量）重複連線查詢與過大連線池競爭**：非 Admin 每次查詢先打 6-table `vd_auction` 驗證 `IsTest`，再第二次取連線查子視圖；且 `6 × 50 = 300` 上限過大連線池對 4 核 SQL Server Express 造成上下文切換爭奪。

#### 核心優化實作總覽
1. **SQL 層精簡與 Scalar UDF Inlining（`sql/02_views.sql`, `sql/03_procedures.sql`）**：
   - 新增輕量 4 欄視圖 `dbo.vd_auction_meta (aid, ItemID, CategoryID, IsTest)`（已授權 `SELECT` 給 `api_role`）。
   - 將 `dbo.fn_NormalizeSpecToken` 改為自包含內聯寫法（不再嵌套呼叫 `fn_CompactSpecToken`）；在 `sp_CheckCompatibilityCustom` 移除 `INSERT @rules` 對已標準化商品規格重複執行 `OUTER APPLY fn_CanonicalizeSpecText` 之全表 `LIKE` 掃描，並對 `@SpecsJson = N'[]'` 略過 `OPENJSON` 與解析查詢。
   - **實測成效**：`sp_CheckCompatibilityCustom('B650')` 單次 SQL 耗時從 `88.05–93.44 ms` 降至 **`17.86–20.29 ms`**（`''` 僅 **`6.52 ms`**），`seed_perf_db.py` 建置時間同步從 `33s` 縮短至 `24s`。
2. **單一往返 `pyodbc nextset` 批次查詢與直出 JSON Bytes（`app/core/db.py`, `app/core/config.py`）**：
   - 新增 `query_public_child` 與 `query_auction_compat_meta`，以單一 DB 連線批次一次送出 `vd_auction_meta` + 目標查詢（`query_public_child` 實測 **`1.45 ms`**、`query_auction_compat_meta` 僅 **`0.87 ms`**）；`_run()` 改為 tuple 解構；新增 `fast_json_bytes` / `fast_json_response` 跳過重複 `jsonable_encoder`（序列化降約 `10×`）。
   - 依 4 核 SQL Server Express 收斂預設為 `8` 個 Uvicorn workers × `DB_POOL_SIZE=12, DB_MAX_OVERFLOW=12`、`ANYIO_THREAD_LIMIT=60`。
3. **Event-Loop 直通非同步驗證與多層預編碼位元組快取（`app/core/security.py`, `app/routers/*`）**：
   - 將 `get_current_member`、`get_optional_member`、`require_admin`、`read_public`、`check_compatibility_custom` 與 `auth.me` 改為 **`async def`**：無 token 直接返回 `None`、快取命中直接在事件迴圈返回預編碼 `bytes`（0 threadpool 切換），僅於未命中時透過 `run_in_threadpool` 執行 SQL。
   - 新增雙層內容定址相容性快取：`_auction_compat_meta_cache (aid → (CategoryID, IsTest, specs_sig))` + `_compat_result_cache ((CategoryID, specs_sig, ...) → bytes)`，讓同品類同規格商品跨 `1,160` 筆拍賣共享快取結果。
   - 新增 `_public_child_cache`（`specs`/`images` `30s` 唯讀快取）與 `_auctionlist_cache`（預設 `AUCTIONLIST_CACHE_TTL_SEC=1.5s`，區分 `(cid, status, sort, is_admin)`），並於 `create_auction`、`cancel_auction`、`close_auction` 及 `admin.py` 異動時主動失效；即時性端點（`bids`/`comments`/`auction`/`place_bid` 等）維持完全不快取。
4. **C HTTP 解析與平衡器緩衝調校（`perf/tcp_lb.py`, `perf/run_benchmark.py`, `perf/run_perf.bat`）**：
   - 啟用 `uvicorn --http httptools --no-access-log`，[tcp_lb.py](../perf/tcp_lb.py) `_pipe` 擴大緩衝至 `256 KB` 並僅於寫入緩衝超過 `256 KB` 時 `drain()`。

#### Phase 3 優化後 D1–D4 與 8 項全景不變量實測（`v3_2000vu_opt`）
- **D1 (`aid=1215`)**：**PASS** — `Sold`、`accepted_bids=132`、`extend_count=2`、`15,100` 元、得標者 `MemberID=19`、`late_bids=0`
- **D2 (`aid=1216`)**：**PASS** — `Unsold`、`bid_count=19`、`top_amount=3,000`（`< ReservePrice=5,000`）、`late_bids=0`
- **D3 (`aid=1217`)**：**PASS** — `Sold`、`extend_count=1`、`4,000` 元、得標者 `MemberID=19`、`late_bids=0`
- **D4a / D4b (`aid=1218`)**：**PASS** — D4a 相隔 **`21 ms`** 攔截跳漲並回傳 `409 OUTBID_RAPID_JUMP`（`MinNextBid=6,100`）；D4b 500 路同時非同步請求 **`1`** 筆高價成交 `21,000` 元、**`499`** 筆拒收（其中 `42` 筆 `IsRapidJumpOutbid=1`，時間差 `min=1 ms / median=10,427 ms / max=10,696 ms`），DB `FailureLogCount=500` 1:1 完全吻合。
- **全景不變量稽核（`sp_VerifyPerfInvariants` + 測試隔離）**：
  - 高吞吐壓測下共成交/處理 `TotalBids=9,455`、`TotalComments=4,543`、`TotalBidFailures=3,272`（`RapidJumpOutbidFailures=1,218`）、`ExtendedAuctions=2`。
  - **8 項一致性和違規計數器全為 `0`**（`BidCountMismatch`、`CommentCountMismatch`、`PriceMismatch`、`DuplicateAmount`、`LateBidAfterEndOrClose`、`SoldDealMismatch`、`DealOnNonSoldAuction`、`BidWhilePausedViolations` 全 `0`），`isolation_failures = []`。

#### 四階段整體效能對照表（全面追平並大幅超越 Phase 2）

| 整體指標 | Phase 1 Baseline (`perf-baseline`, 800 VUs) | Phase 2 After (`perf-after`, 800 VUs) | Phase 3 優化前 (`perf-2000vu`, 2,000 VUs) | Phase 3 優化後 (`perf-2000vu-opt`, 2,000 VUs / 500 併發) | 相較 Phase 2 (`800 VUs`) 表現 |
| :--- | ---: | ---: | ---: | ---: | :--- |
| 伺服器拓樸 | `1` Uvicorn worker | `4` Uvicorn workers | `6` 單工 (`8011..8016`) + `tcp_lb` | `8` 單工 (`8011..8018`, `httptools`) + `tcp_lb` | **2.5× VUs 壓力下維持 4×125 滿載併發** |
| 總請求數（Requests） | `8,179` | `27,274` | `22,968` | **`101,957`** | **+273.82% (`3.74×`)** |
| 失敗數（Failures / %） | `0` (`0.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | **`0` (`0.00%`)** | **維持 0.00%** |
| 總吞吐量（RPS） | `89.68 req/s` | `306.05 req/s` | `255.80 req/s` | **`1,137.69 req/s`**（尖峰 `~1,450 req/s`） | **+271.73% (`3.72×` Phase 2)** |
| 平均延遲（Avg） | `5,369.05 ms` | `677.84 ms` | `1,594.53 ms` | **`17.41 ms`** | **-97.43% (`38.9×` 加速)** |
| 中位數延遲（P50） | `6,900 ms` | `570 ms` | `1,500 ms` | **`7.0 ms`** | **-98.77% (`81.4×` 加速)** |
| P95 延遲 | `8,400 ms` | `2,000 ms` | `4,000 ms` | **`53.0 ms`** | **-97.35% (`37.7×` 加速)** |
| P99 延遲 | `9,000 ms` | `2,600 ms` | `5,000 ms` | **`240.0 ms`** | **-90.77% (`10.8×` 加速)** |
| 最大延遲（Max） | `12,889.67 ms` | `4,357.80 ms` | `10,167.80 ms` | **`2,142.82 ms`** | **-50.83% (`2.03×` 縮短)** |

#### Phase 3 優化後（`perf-2000vu-opt`, 2,000 VUs / 500 同時併發）端點明細表

| Method | Endpoint | Requests | Fails | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auctionlist/cid/0` | 14,096 | 0 | 157.29 | 18.96 | 4 | 40 | 490 | 1,059.17 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 8,488 | 0 | 94.71 | 25.30 | 5 | 110 | 440 | 1,008.25 |
| `GET` | `/api/public/auction/aid/[aid]` | 16,880 | 0 | 188.36 | 17.12 | 9 | 51 | 150 | 767.12 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 14,018 | 0 | 156.42 | 13.46 | 6 | 42 | 130 | 2,142.82 |
| `GET` | `/api/public/bids/aid/[aid]` | 8,401 | 0 | 93.74 | 16.52 | 9 | 49 | 150 | 730.63 |
| `GET` | `/api/public/specs/aid/[aid]` | 5,699 | 0 | 63.59 | 14.23 | 7 | 45 | 150 | 419.82 |
| `GET` | `/api/public/categorytree/rootid/0` | 5,683 | 0 | 63.41 | 5.63 | 3 | 13 | 56 | 200.17 |
| `GET` | `/api/public/comments/aid/[aid]` | 5,537 | 0 | 61.78 | 16.19 | 8 | 47 | 170 | 414.05 |
| `GET` | `/api/public/images/aid/[aid]` | 5,697 | 0 | 63.57 | 10.28 | 6 | 30 | 82 | 229.60 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 4,022 | 0 | 44.88 | 5.77 | 4 | 14 | 44 | 228.82 |
| `POST` | `/api/auctions/[hot]/bids` | 3,007 | 0 | 33.55 | 24.92 | 14 | 82 | 220 | 518.49 |
| `POST` | `/api/auctions/[open]/bids` | 2,889 | 0 | 32.24 | 23.89 | 14 | 73 | 190 | 849.46 |
| `GET` | `/api/public/synonyms/cid/0` | 2,019 | 0 | 22.53 | 6.10 | 4 | 15 | 48 | 234.10 |
| `POST` | `/api/auctions/[aid]/comments` | 1,500 | 0 | 16.74 | 25.79 | 13 | 81 | 230 | 802.02 |
| `GET` | `/api/me/bids` | 1,482 | 0 | 16.54 | 39.62 | 16 | 160 | 260 | 509.57 |
| `GET` | `/api/auth/me` | 939 | 0 | 10.48 | 11.20 | 6 | 33 | 110 | 333.84 |
| `POST` | `/api/auctions/[paused]/bids` | 699 | 0 | 7.80 | 19.69 | 12 | 64 | 200 | 330.88 |
| `GET` | `/api/admin/auctions` | 424 | 0 | 4.73 | 88.15 | 37 | 380 | 520 | 768.00 |
| `GET` | `/api/me/listings` | 313 | 0 | 3.49 | 49.86 | 22 | 180 | 290 | 641.29 |
| `POST` | `/api/auth/login` | 164 | 0 | 1.83 | 370.27 | 360 | 440 | 560 | 577.94 |

---

### 5.7 Phase 4：三輪遞迴優化實測（`perf-r1` → `perf-r2` → `perf-r3`）與 50,000 競標 / 500,000 瀏覽水平擴展藍圖

針對「同時競標併發 50,000、瀏覽併發 500,000」方向，在本機單機（Windows 12 核心 / 16 執行緒 + SQL Server 2022 Express 4 核心硬上限）執行 **3 輪遞迴優化壓測**，壓測配置統一使用 **10:1 瀏覽：出價（`PERF_PROFILE=hyper`，極限思考時間 `0.05–0.15s`，2,000 VUs / 500 同時在途併發滿載）**，並同步逐輪拉高熱門單一拍賣瞬間搶標風暴 **`D4c`**（`2,000` → `5,000` → **`10,000`** 筆同時 Keep-Alive 出價，且維持 100% `BidFailureLog` ACID 持久化與 0 死鎖）。

#### 5.7.1 三輪遞迴演進架構

1. **Round 1（`perf-r1` / `v4_r1_bid_fastpath`）：單調價格快速閘道 + SQL Group Commit Batcher**
   - [sql/01_tables.sql](../sql/01_tables.sql)、[sql/02_views.sql](../sql/02_views.sql)、[sql/03_procedures.sql](../sql/03_procedures.sql)：在 `dbo.Auction` 新增 `LastBidTime`、`WindowBasePrice`、`WindowStartTime`；`sp_PlaceBid` 於進入 `BEGIN TRAN (UPDLOCK, HOLDLOCK)` 前先做 Lock-Free 單調價格預檢；新增 `sp_RecordBidFailuresBatch`（表變數 + `MERGE ... OUTPUT` + `AuditLog` 單一交易批次寫入，250 筆僅 `30.08 ms` = `8,311 rows/s`）。
   - [bid_gate.py](../app/core/bid_gate.py)、[auctions.py](../app/routers/auctions.py)、[public.py](../app/routers/public.py)：實作 `AuctionPriceGate`（距截標 `> 200ms` 且未暫停時攔截確定低於門檻之出價）與 `GroupCommitFailureBatcher`（`2 ms` 窗口 coalescing），並加入 `0.5s` `auction` / `bids` / `comments` 預編碼位元組快取與異動主動失效。
   - 壓測驅動改良：[test_deadline_concurrency.py](../perf/test_deadline_concurrency.py) 改為預熱 Keep-Alive `http.client` 連線池，解決 `httpx.AsyncClient` 在 Windows `ProactorEventLoop` 大量新建連線鎖死問題。
2. **Round 2（`perf-r2` / `v5_r2_shared_hub`）：跨 Worker 共享記憶體 Seqlock 中樞 + 純 ASGI 安全標頭 + 直連多埠 L4**
   - [shm_gate.py](../app/core/shm_gate.py)：基於 `multiprocessing.shared_memory.SharedMemory` + Windows Named Mutex 實作 `4096` 槽位 Seqlock 共享表中樞（`SharedGateHub`），讓 `8` 個 Uvicorn workers 在 `< 1 µs` 無鎖同步最高標價、延標狀態與 `list_ver` / `comment_ver` / `meta_ver` / `global_image_ver` 快取版本標籤（`DETAIL_CACHE_TTL_SEC` 提升至 `5.0s`）。
   - [main.py](../app/main.py)：移除高開銷 `@app.middleware("http")`（`BaseHTTPMiddleware`），改為零配置純 ASGI `SecurityHeadersASGIMiddleware`。
   - [run_benchmark.py](../perf/run_benchmark.py)、[locustfile.py](../perf/locustfile.py)：新增 `--direct-backends` 讓 `8` 個 Locust workers 與 `D4`/`D4c` 直連 `8011..8018`，消除單進程 [tcp_lb.py](../perf/tcp_lb.py) 代理瓶頸，並將 `D4c` 升級至 **5,000 筆** 同時搶標。
3. **Round 3（`perf-r3` / `v6_r3_hyper_scale`）：`HyperEdgeASGIMiddleware` 邊緣快速通道 + JWT/Member 雙重快取 + `WITH (NOLOCK)` Batch 計數**
   - [main.py](../app/main.py)、[public.py](../app/routers/public.py)、[security.py](../app/core/security.py)：新增 `HyperEdgeASGIMiddleware` 於 ASGI 最外層攔截「未登入公開快取命中（`GET /api/public/...`）」與「已暖身會員確定失敗出價（`POST /api/auctions/{aid}/bids`）」，直接繞過 FastAPI 路由 / Pydantic / DI / `AppError` 例外展開並保留完整安全標頭、白名單、`IsTest` 隔離與 `X-Server-Time`；搭配 `30s` 已驗證 `_jwt_cache` 與版本校驗護航之 `60s` 詳情 / `300s` 靜態 / `5s` 列表快取。
   - [sql/03_procedures.sql](../sql/03_procedures.sql)、[bid_gate.py](../app/core/bid_gate.py)、[auctions.py](../app/routers/auctions.py)：`sp_RecordBidFailuresBatch` 在 `COMMIT` 後之 `COUNT(*)` 查詢加上 `WITH (NOLOCK)` 消除跨連線 S-lock 爭奪；批次上限擴大至 `500` 筆 / `4ms`；`D4c` 進一步倍增至 **10,000 筆** 同時搶標。

#### 5.7.2 三輪效能實測對照表（`perf-r1` → `perf-r2` → `perf-r3`）

| 評估指標 | Round 1 (`perf-r1` / `v4_r1_bid_fastpath`) | Round 2 (`perf-r2` / `v5_r2_shared_hub`) | Round 3 (`perf-r3` / `v6_r3_hyper_scale`) | R3 相較 R1 變化 |
| :--- | ---: | ---: | ---: | :--- |
| **系統拓樸與快取** | `8` 單工 + `tcp_lb`，獨立記憶體閘道，`0.5s` TTL | `8` 單工直連，跨進程 `SharedMemory` Seqlock，純 ASGI 標頭 | `8` 單工直連 + **`HyperEdge`** ASGI 邊緣快道 + JWT 快取 + `NOLOCK` | 全方位去除代理與框架層開銷 |
| **Locust 模式 / 併發** | `hyper` (`10:1`), 2,000 VUs, 4×125 (`500` 滿載) | `hyper` (`10:1`), 2,000 VUs, 8×62/63 (`500` 滿載) | `hyper` (`10:1`), 2,000 VUs, 8×62/63 (`500` 滿載) | 維持 `500` 滿載高壓 |
| **總請求數（60s `hyper`）** | `67,366` | `72,749` | **`103,275`** | **`+53.30%`** |
| **失敗數（Failures / %）** | **`0` (`0.00%`)** | **`0` (`0.00%`)** | **`0` (`0.00%`)** | **全程零失敗** |
| **平均吞吐量（Avg RPS）** | `1,129.73 req/s` | `1,244.47 req/s` | **`1,742.75 req/s`** | **`+54.26%`**（Baseline 之 **`19.43×`**） |
| **尖峰 10s 滾動吞吐量（Peak RPS）** | `1,253.80 req/s` | `1,420.90 req/s` | **`1,899.40 req/s`** | **`+51.49%`**（Baseline 之 **`21.18×`**） |
| **平均延遲（Avg）** | `402.02 ms` | `328.87 ms` | **`211.06 ms`** | **`-47.50%`** |
| **中位數延遲（P50）** | `380.0 ms` | `300.0 ms` | **`220.0 ms`** | **`-42.11%`** |
| **P95 / P99 延遲** | `560.0 ms` / `710.0 ms` | `660.0 ms` / `980.0 ms` | **`370.0 ms` / `500.0 ms`** | **`-33.93%` / `-29.58%`** |
| **最大延遲（Max）** | `11,153.91 ms` | `2,927.41 ms` | **`2,641.99 ms`** | **`-76.31%`（縮短 4.22×）** |
| **D4b（500 路跳價搶標 P50 / Max）** | `649.0 ms` / `875 ms`（497/497 標記） | `417.0 ms` / `569 ms`（496/496 標記） | **`336.0 ms` / `478 ms`**（498/498 標記） | **`-48.23%` / `-45.37%`** |
| **D4c 熱門搶標風暴規模** | **`2,000` 筆**（`200` conns, `1.2742 s`） | **`5,000` 筆**（`256` conns, `2.6346 s`） | **`10,000` 筆**（`320` conns, `5.3759 s`） | **風暴規模放大 `5.0×`** |
| **D4c 搶標吞吐（`bids/s`）** | `1,569.56 bids/s` | **`1,897.82 bids/s`** | **`1,860.17 bids/s`**（萬筆長壓） | 穩定維持 `~1,900 bids/s`（100% `FailureLog` 1:1 寫入） |
| **D4c 延遲（P50 / P95 / Max）** | `107.01` / `197.71` / `282.10 ms` | `91.99` / `294.49` / `803.01 ms` | `112.97` / `398.60` / `1,330.69 ms` | 在 5× 流量下仍全數 `<= 1.33s` |
| **8 項 DB 不變量與測試隔離** | 全數 **`0`**（`TotalBidFailures=4,344`） | 全數 **`0`**（`TotalBidFailures=7,505`） | **全數 `0`**（`TotalBidFailures=13,772`） | **0 死鎖、0 帳務誤差、0 隔離洩漏** |

#### 5.7.3 Round 3（`v6_r3_hyper_scale`）端點效能明細（10:1 `hyper` 模式）

| Method | Endpoint | Requests | Fails | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auction/aid/[aid]` | 18,850 | 0 | 318.09 | 222.73 | 230 | 380 | 490 | 803.54 |
| `GET` | `/api/public/auctionlist/cid/0` | 16,168 | 0 | 272.83 | 184.19 | 190 | 330 | 530 | 1,538.24 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 10,630 | 0 | 179.38 | 197.90 | 210 | 330 | 410 | 2,641.99 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 9,543 | 0 | 161.04 | 189.82 | 200 | 350 | 490 | 1,086.15 |
| `GET` | `/api/public/bids/aid/[aid]` | 9,339 | 0 | 157.59 | 233.36 | 240 | 390 | 500 | 996.25 |
| `GET` | `/api/public/comments/aid/[aid]` | 6,327 | 0 | 106.77 | 235.73 | 250 | 390 | 500 | 819.80 |
| `GET` | `/api/public/specs/aid/[aid]` | 6,290 | 0 | 106.14 | 236.53 | 250 | 390 | 500 | 716.09 |
| `GET` | `/api/public/images/aid/[aid]` | 6,268 | 0 | 105.77 | 177.87 | 140 | 360 | 490 | 723.91 |
| `GET` | `/api/public/categorytree/rootid/0` | 6,180 | 0 | 104.29 | 175.22 | 190 | 310 | 370 | 723.26 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 3,090 | 0 | 52.14 | 181.92 | 200 | 320 | 370 | 606.18 |
| `POST` | `/api/auctions/[open]/bids` | 2,599 | 0 | 43.86 | 282.52 | 270 | 480 | 680 | 950.94 |
| `POST` | `/api/auctions/[hot]/bids` | 2,588 | 0 | 43.67 | 280.39 | 270 | 480 | 660 | 983.03 |
| `GET` | `/api/public/synonyms/cid/0` | 1,457 | 0 | 24.59 | 178.14 | 190 | 310 | 360 | 417.91 |
| `POST` | `/api/auctions/[aid]/comments` | 1,311 | 0 | 22.12 | 254.55 | 260 | 410 | 520 | 733.44 |
| `GET` | `/api/me/bids` | 1,218 | 0 | 20.55 | 265.25 | 270 | 440 | 600 | 896.13 |
| `POST` | `/api/auctions/[paused]/bids` | 656 | 0 | 11.07 | 251.65 | 250 | 420 | 520 | 752.04 |
| `GET` | `/api/auth/me` | 388 | 0 | 6.55 | 186.48 | 200 | 330 | 420 | 439.20 |
| `GET` | `/api/admin/auctions` | 197 | 0 | 3.32 | 308.60 | 290 | 530 | 1,000 | 1,060.23 |
| `GET` | `/api/me/listings` | 132 | 0 | 2.23 | 280.21 | 280 | 440 | 550 | 847.11 |
| `POST` | `/api/auth/login` | 44 | 0 | 0.74 | 1,716.11 | 1,700 | 2,000 | 2,053 | 2,053.16 |

#### 5.7.4 單機物理上限診斷與「50,000 同時競標 / 500,000 同時瀏覽」水平擴展量化藍圖

- **單機實測物理極限**：在「壓力機（8 Locust processes） + API（8 Uvicorn processes） + SQL Server 2022 Express（硬上限 4 核心 / 1.41 GB Buffer Pool）」共用同一台 12 實體核心 Windows 主機與單一 Loopback（ephemeral ports 上限約 16,384）下，實測極限為 **混合瀏覽 `1,743 req/s`（尖峰 `1,899 req/s`）** 與 **單場熱門搶標 `1,860–1,898 bids/s`**；單一 OS 節點無法靠垂直調校突破 SQL Express 4 核、Python GIL 與 Windows 埠口數上限直上 50,000 / 500,000。
- **依 Round 3 實測單節點基準推算之叢集水平擴展藍圖**：
  1. **500,000 同時瀏覽併發（`5–10s` 真實頁面思考時間下約 `50,000–100,000 req/s`；或長連線推送 + 短輪詢）**：
     - **CDN / Nginx 邊緣快取層（2–4 台 Anycast / Nginx Edge）**：承接 `categorytree`、`compatrules`、`synonyms`、`images`、`specs` 與 `1–5s` 短效 `auctionlist`（佔總瀏覽流量 ~75–85%），回源流量可降至 **`~10,000–20,000 req/s`**。
     - **無狀態 FastAPI + `HyperEdgeASGIMiddleware` API 節點（`8` workers/節點，保守以 R3 混合實測 `1,900 req/s` 計）**：僅回源需 **`6–11` 台 API 節點**；若關閉 CDN 全量直擊 origin（`50,000–100,000 req/s`），則線性擴展為 **`27–53` 台同規格 8-worker API 節點**，搭配 **1–2 台 SQL Read Replica** 吸收低頻快取未命中查詢。
  2. **50,000 同時熱門競標併發（瞬間 `~50,000 bids/s` 搶標風暴）**：
     - **API Fast-Reject 層**：依 Round 3 單台 8-worker 節點實測 **`1,860–1,898 bids/s`** 估算，無狀態邊緣閘道層需橫向部署 **`27–30` 台 8-worker API 節點**（前端由 L4/L7 負載平衡器終止 Keep-Alive / HTTP/2 連線）。
     - **分散式原子價格閘道（Redis Cluster + Lua Script）**：將本機 [shm_gate.py](../app/core/shm_gate.py) 的 Seqlock 單調價格與快取版本號外移至依 `AuctionID` 分片之 Redis Cluster（單分片 Lua script `> 50,000–100,000 ops/s`），確保跨 30 台 API 節點於 `< 0.5 ms` 同步大幅跳價並維持高價搶標仍 100% 交由 DB 交易仲裁。
     - **非同步失敗寫入管線 + SQL Server Enterprise / 分片 OLTP**：`sp_PlaceBid (UPDLOCK, HOLDLOCK)` 僅處理少數價格高於閘道之有效競標；大量確定失敗之低價出價經 **Kafka / Partitioned Queue** 交由 `6–8` 條批次寫入消費者呼叫現有 `sp_RecordBidFailuresBatch`（本機實測 `250` 筆批次僅 `30.08 ms` ≈ `8,311 rows/s`/線程），即可在移除 SQL Express 4 核心限制後無鎖達成 `50,000 BidFailureLog/s` 1:1 持久化寫入。

---

### 5.8 Round 4 單機最大可測併發推升（`perf-r4` / `v7_r4_max_host` — 5,000 VUs / 600 In-Flight + 16,000-Bid Storm）

在同台實體主機極限條件下執行 Round 4 深化調優，核心目標為在 **大幅拉升併發壓力（Locust `2,000 → 5,000` VUs、`500 → 600` 在途連線；`D4c` `10,000 → 16,000` 筆 / `320 → 352` 連線 / 4 併發發送程序）** 的同時，讓 **每一項吞吐量與每一項延遲分位數（Avg / P50 / P95 / P99 / Max / D4b / D4c）全面嚴格優於 Round 3（`perf-r3`）**。

#### 5.8.1 Round 4 關鍵架構優化

1. **全量啟動期快取預熱 + ODBC 連線池預熱 + 相容 SP 執行計畫預編譯**（[public.py](../app/routers/public.py)、[main.py](../app/main.py)、[config.py](../app/core/config.py)）：
   - `PREWARM_PUBLIC_CACHE=true` 時，8 個 Uvicorn worker 於 lifespan 啟動期間一次批次預載全站非測試拍賣詳情、規格、圖片、出價、留言、分類樹、同義詞、`vd_compat_rule`、`vd_auctionlist` 與 `bid_gate`，並預先建立 `min(4, DB_POOL_SIZE)` 條活躍 ODBC 連線與執行 1 次 `sp_CheckCompatibilityCustom` 預編譯 SQL 執行計畫，消除 `t=0–6s` 首次編譯（`655 ms`）與冷池握手震盪。
   - 調升長穩態安全快取 TTL（`DETAIL_CACHE_TTL_SEC=300.0`、`AUCTIONLIST_CACHE_TTL_SEC=15.0`、`AuctionPriceGate.ttl_sec=120.0`，並由 `shm_hub` Seqlock 版本號護航即時一致性）。
2. **`AsyncSingleFlight` 防快取擊穿 + 跨 Worker 共享記憶體相容快取**（[cache.py](../app/core/cache.py)、[shm_gate.py](../app/core/shm_gate.py)、[auctions.py](../app/routers/auctions.py)）：
   - 新增 `AsyncSingleFlight`（`WeakKeyDictionary` per-loop + `asyncio.shield`）合併同機同 key 並發快取回源查詢；在 `SharedGateHub` 擴充 `512 × 4096B` Lock-Free Seqlock 相容結果共享槽（4 探測槽位＋16-byte BLAKE2b 鍵摘要），並於 `_load_compat` 外層加入 per-loop `asyncio.Semaphore(1)` 與共享記憶體雙重檢查，讓單次計算結果在微秒級跨 8 worker 共享。
3. **`HyperEdgeASGIMiddleware` 擴充至暫停商品與自訂相容檢查 + Windows 1ms 高精度計時**（[main.py](../app/main.py)、[bid_gate.py](../app/core/bid_gate.py)）：
   - `AuctionPriceGate.check_fast_reject` 納入「已暫停拍賣（`bidding_paused`）」秒拒、`POST /api/auctions/{aid}/compatibility/custom` 未登入邊緣快路徑，以及 lifespan 啟動時呼叫 Windows `winmm.timeBeginPeriod(1)` / 結束還原 `timeEndPeriod(1)`。
4. **事件驅動 `GroupCommitFailureBatcher` + `sp_RecordBidFailuresBatch` `CROSS APPLY` 統計優化 + 4 程序高併發風暴**（[bid_gate.py](../app/core/bid_gate.py)、[sql/03_procedures.sql](../sql/03_procedures.sql)、[test_deadline_concurrency.py](../perf/test_deadline_concurrency.py)）：
   - `GroupCommitFailureBatcher` 導入 `asyncio.Event`（`flush_window_sec=0.006, max_batch_size=500, immediate_threshold=40, max_concurrent_flushes=1`），在低併發維持 `<= 6ms` 窗口匯集、達門檻立即 Zero-Wait 批次送出；`sp_RecordBidFailuresBatch` 提交後計數改採 `SELECT DISTINCT AuctionID, BidderID ... CROSS APPLY`，免除重複 pair 掃描。
   - 壓測客戶端支援多程序 `--storm-procs 4` 與 `pre_fire_hook` / `go_file` 雙屏障對齊，消除多程序啟動暖身對 `D4b`/`D4c` 跳價時間差的干擾。

#### 5.8.2 Round 3 vs Round 4（`v7_r4_max_host`）實測對照表

| 評估指標 | Round 3 (`perf-r3` / `v6_r3_hyper_scale`) | Round 4 (`perf-r4` / `v7_r4_max_host`) | R4 相較 R3 改善幅度 |
| :--- | ---: | ---: | :--- |
| **Locust 虛擬使用者 / 在途上限** | `2,000` VUs / `500` in-flight (8×62/63) | **`5,000` VUs / `600` in-flight** (8×75 滿載) | **VUs `2.50×`、在途併發 `+20.0%`** |
| **總請求數（60s `hyper`）** | `103,275` | **`155,429`** | **`+50.50%`** |
| **失敗數（Failures / %）** | `0` (`0.00%`) | **`0` (`0.00%`)** | **全程零失敗** |
| **平均吞吐量（Avg RPS）** | `1,742.75 req/s` | **`2,623.75 req/s`** | **`+50.55%`**（Baseline 之 **`29.26×`**） |
| **尖峰 10s 滾動吞吐（Peak RPS）** | `1,899.40 req/s` | **`3,166.80 req/s`** | **`+66.73%`**（Baseline 之 **`35.31×`**） |
| **平均延遲（Avg）** | `211.06 ms` | **`181.13 ms`** | **`-14.18%`** |
| **中位數 / P95 / P99 延遲** | `220.0` / `370.0` / `500.0 ms` | **`200.0` / `290.0` / `350.0 ms`** | **`-9.09%` / `-21.62%` / `-30.00%`** |
| **最大延遲（Aggregated Max）** | `2,641.99 ms` | **`1,762.85 ms`** | **`-33.28%`**（非登入端點全數 `<= 596.29 ms`） |
| **D4b（500 路跳價搶標 P50 / Max）** | `336.0 ms` / `478 ms`（498/498 標記） | **`60.0 ms` / `75 ms`**（498/498 標記） | **`-82.14%` / `-84.31%`** |
| **D4c 熱門搶標風暴規模與程序** | `10,000` 筆 / `320` conns / `1` proc (`5.3759 s`) | **`16,000` 筆 / `352` conns / `4` procs (`3.1087 s`)** | **風暴 `+60.0%`、耗時 `-42.17%`** |
| **D4c 搶標吞吐（`bids/s`）** | `1,860.17 bids/s` (R2: `1,897.82`) | **`5,146.88 bids/s`** | **`+176.69%`（R3 之 `2.77×`）** |
| **D4c 延遲（P50 / P95 / P99 / Max）** | `112.97` / `398.60` / `588.39` / `1,330.69 ms` | **`62.39` / `91.14` / `107.98` / `144.34 ms`** | **`-44.77%` / `-77.13%` / `-81.65%` / `-89.15%`** |
| **8 項 DB 不變量與測試隔離 / Log** | 全數 `0`（`TotalBidFailures=13,772`） | **全數 `0`**（`TotalBidFailures=22,168`，`uvicorn.log = 0 B`） | **0 死鎖、0 帳務誤差、0 隔離洩漏** |

#### 5.8.3 Round 4（`v7_r4_max_host`）端點效能明細（5,000 VUs / 600 In-Flight `hyper`）

| Method | Endpoint | Requests | Fails | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET` | `/api/public/auction/aid/[aid]` | 28,361 | 0 | 478.75 | 192.25 | 210 | 300 | 340 | 543.50 |
| `GET` | `/api/public/auctionlist/cid/0` | 23,596 | 0 | 398.32 | 160.22 | 180 | 260 | 310 | 440.29 |
| `POST` | `/api/auctions/[aid]/compatibility/custom` | 15,595 | 0 | 263.25 | 159.75 | 180 | 260 | 300 | 483.75 |
| `GET` | `/api/public/auctionlist/cid/[cid]` | 14,240 | 0 | 240.38 | 161.11 | 180 | 270 | 310 | 425.25 |
| `GET` | `/api/public/bids/aid/[aid]` | 14,143 | 0 | 238.74 | 199.43 | 220 | 300 | 350 | 528.51 |
| `GET` | `/api/public/categorytree/rootid/0` | 9,578 | 0 | 161.68 | 158.91 | 180 | 260 | 300 | 413.76 |
| `GET` | `/api/public/comments/aid/[aid]` | 9,472 | 0 | 159.89 | 203.01 | 220 | 300 | 350 | 463.31 |
| `GET` | `/api/public/specs/aid/[aid]` | 9,340 | 0 | 157.67 | 202.70 | 220 | 300 | 350 | 523.94 |
| `GET` | `/api/public/images/aid/[aid]` | 9,310 | 0 | 157.16 | 139.38 | 110 | 270 | 330 | 466.00 |
| `GET` | `/api/public/compatrules/cid/[cid]` | 4,495 | 0 | 75.88 | 158.03 | 180 | 260 | 300 | 392.50 |
| `POST` | `/api/auctions/[hot]/bids` | 4,293 | 0 | 72.47 | 243.84 | 240 | 340 | 430 | 581.78 |
| `POST` | `/api/auctions/[open]/bids` | 4,213 | 0 | 71.12 | 239.91 | 240 | 340 | 410 | 596.29 |
| `GET` | `/api/public/synonyms/cid/0` | 2,212 | 0 | 37.34 | 161.59 | 180 | 260 | 300 | 378.49 |
| `GET` | `/api/me/bids` | 2,143 | 0 | 36.18 | 233.83 | 240 | 320 | 380 | 544.50 |
| `POST` | `/api/auctions/[aid]/comments` | 2,139 | 0 | 36.11 | 226.97 | 230 | 310 | 360 | 452.54 |
| `POST` | `/api/auctions/[paused]/bids` | 1,050 | 0 | 17.72 | 165.67 | 190 | 270 | 310 | 376.21 |
| `GET` | `/api/auth/me` | 625 | 0 | 10.55 | 162.49 | 180 | 270 | 330 | 378.87 |
| `GET` | `/api/admin/auctions` | 315 | 0 | 5.32 | 255.05 | 250 | 370 | 400 | 570.78 |
| `GET` | `/api/me/listings` | 187 | 0 | 3.16 | 241.66 | 240 | 340 | 378 | 378.65 |
| `POST` | `/api/auth/login` | 122 | 0 | 2.06 | 1,349.78 | 1,300 | 1,600 | 1,700 | 1,762.85 |

---

## 6. 正式環境擴展演進建議

1. **`vd_auctionlist` Keyset 分頁與後台列表瘦身**：Phase 3 優化已導入 `CommentCount` 反正規化、`vd_auction_meta`、審核圖片過濾覆蓋索引與 `1.5s` 主動失效列表快取（`/api/public/auctionlist/cid/0` P50 已降至 `4 ms`）；若商品數成長至數十萬筆，建議進一步為 `auctionlist` 與 `/api/admin/auctions` 改為 Keyset Pagination，將單次回傳筆數由 `TOP (200)` 收斂至每頁 20–40 筆。
2. **Redis 分散式跨進程快取與失效匯流排**：目前 `8` 個 Uvicorn workers 各維持獨立記憶體 `TTLCache`（且 `place_bid` / `add_comment` 成功後尚未對所有 worker 廣播 `auctionlist` 失效，依賴 `1.5s` 短效過期同步；單筆 `auction`／`bids`／`comments` 仍為即時直查 DB）；若擴展至多台主機或要求跨進程零延遲同步，建議以 Redis Pub/Sub 統一快取與停權失效通知，並保留單一獨立排程執行 `sp_CloseExpiredAuctions`。
3. **正式反向代理、Linux 多工與 WebSocket / SSE 主動推播**：目前開發壓測環境以 `8` 獨立單工 Uvicorn + `httptools` + [tcp_lb.py](../perf/tcp_lb.py) 達成 `1,137.69 req/s` 與 `7 ms` P50；正式上線建議前置 Nginx / Caddy 或部署於 Linux 容器搭配 `aioodbc`／SSE／WebSocket，除出價當下結構化 409 回傳與 `GET /api/me/bid-failures` 查詢外，亦可主動將最新最高標價與被超越通知推播給正在瀏覽同商品的所有買家。
