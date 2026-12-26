# AI 協作決策、抓錯驗證與課程問答紀錄（`ai.md`）

- **專案名稱**：競標交易平台（二手電腦零件・影音設備・攝影器材）
- **學號／姓名**：`113321077 陳溢謙`
- **依據規範**：強調 **Understand → Verify → Test → Modify → Commit** 與 **AI-assisted engineering reasoning**——不以完成程式碼當成終點，而是完整記錄設計取捨、**實測抓出 AI 錯誤或假設失效的驗證過程**，並逐題深度回答簡報最後兩頁之 Web Programming 與 Database Systems 核心問題。
- **對應文件**：[`README.md`](README.md)（系統導覽）、[`psql.md`](psql.md)（清楚專案目錄、新版 W01–W12 驗收、Live Docker 實測與全 API 用途／合併／冗餘審查）、[`docs/perf_log.md`](docs/perf_log.md)（四輪遞迴壓測完整紀錄）。

---

## 一、AI 使用分級策略與 Git 演進歷程（`A0–A3`）

本專案不同階段採取明確透明的 AI 協作分工：

| 階段 / 分級 | 協作方式 | 工程把關與驗證方法 | 對應 Git Commit / Tag |
| :--- | :--- | :--- | :--- |
| **A0–A1（觀念與規劃設計）** | 以 `/plan` 釐清需求邊界（排除金流物流、`IsTest` 隔離、器材相容規則）與 ER/EER 模型正規化討論 | 人工確認商規與 SQL Server / `TravelTest` 繼承對應後才實作 | `a6a7f2a` (`chore: initialize repository baseline snapshot`) |
| **A2（實作、測試與除錯）** | AI 協助產生預存程序、FastAPI Router 與前後端模組；每筆輸出皆經實機 API 與 `pytest` 驗證並揪錯修正 | 手動操作實測相容性案例（`4070ts`、`7800X3D + B850`、`A7CR`）與資安越權案例 | `c484763`、`78ce357`、`447893a` (`perf-2000vu`) |
| **A3（大規模測試與效能驗證）** | 由 AI 協助撰寫高重複性壓測引擎、多程序搶標風暴腳本與不變量稽核（`perf/`、`scripts/init_db.py`） | 每輪調優必跑 `pytest` + D1–D4c 併發審計 + 8 項 DB 不變量檢查，**數據未超越前一輪或出現瑕疵一律重查重測** | `perf-baseline` (`8a12941`) → `perf-after` (`f14060b`) → `perf-2000vu-opt` (`0580fe0`) → `perf-r1` (`0bbba39`) → `perf-r2` (`471d7de`) → `perf-r3` (`aa59bfc`) → **`perf-r4` (`5b00fc9`)** |

---

## 二、架構與資安工程決策（Problem → AI Suggestion → Verification → Decision）

### 決策 1：全面採用「`vd_*` Views + `sp_*` Stored Procedures + `api_role` 最小權限」
- **Problem**：若直接用 ORM 操作底層資料表或拼接 SQL，一旦後端遭注入攻擊或欄位多傳，`PasswordHash`、隱藏底價（`ReservePrice`）與他人個資皆有外洩風險。
- **AI Suggestion**：FastAPI 層使用通用 `SELECT *` 或 ORM model 存取資料表，在 Pydantic `response_model` 過濾敏感欄位。
- **Verification & Critique**：若只靠 Python Pydantic 過濾，SQL 層依舊可被讀取全表，不符合《SQL Views for FastAPI - 資安設計》強調的**資料庫層縱深防禦（Defense in Depth）**；實測 `test_public_view_does_not_leak_sensitive_columns` 亦確認必須連 `vd_*` 欄位本身都不能包含敏感資料。
- **Decision**：採全資料庫邊界封裝（[`sql/02_views.sql`](sql/02_views.sql)、[`sql/03_procedures.sql`](sql/03_procedures.sql)、[`sql/04_security.sql`](sql/04_security.sql)）。建立低權限帳號 `auction_api`（隸屬 `api_role`），**零資料表直接讀寫權限**，僅 `GRANT SELECT` 於 21 個 `vd_*` 及 `GRANT EXECUTE` 於 27 個對外 `sp_*`（內部 `usp_*` 不授權），靠 Ownership Chaining 完成寫入與底價檢查（`HasReserve` / `ReserveMet` 布林遮罩）。
- **心得（安全優先於便利）**：即使 API 路由誤寫或被測試打探，資料庫帳號本身沒有 `SELECT dbo.Member` 或 `UPDATE dbo.Auction` 的權限，從根本限縮爆炸半徑。

### 決策 2：高併發搶標、防狙擊延標與毫秒級跳價失敗持久化
- **Problem**：當 30–500 人於截標前幾毫秒同時對同一拍賣出價（含大幅跳價超過前一位出價者），如何在保證帳務零誤差的同時，讓落敗者立即收到最新最高價與失敗累計？
- **AI Suggestion**：早期方案僅以 `UPDLOCK, HOLDLOCK` 排隊鎖住出價並在失敗時直接回傳一般 `400` 訊息。
- **Verification & Critique**：在高併發與大幅跳價測試下，一般 `400` 不會記錄失標歷程且缺乏「剛於 N 毫秒前被大幅跳價」警示；而若讓確定低於門檻的 16,000 筆請求全部排隊搶 `UPDLOCK`，會拖垮整個拍賣鎖與 SQL Express CPU。
- **Decision**：保留 [`dbo.sp_PlaceBid`](sql/03_procedures.sql) 的 `UPDLOCK, HOLDLOCK` 作為最終一致性仲裁核心，並於應用／共用記憶體層加入 [`AuctionPriceGate`](app/core/bid_gate.py) + [`SharedGateHub`](app/core/shm_gate.py) 預檢，將確定落敗的請求分流至 `GroupCommitFailureBatcher` 呼叫 [`dbo.sp_RecordBidFailuresBatch`](sql/03_procedures.sql) 寫入 `BidFailureLog` 與 `AuditLog`（維持 **1:1 失敗寫入、回傳 `OUTBID_RAPID_JUMP` 與 `latest_auction`**）。
- **心得**：寫入正確性不可妥協於效能，但「確定合法的寫入」與「確定無效的落後出價」可以用完全不同的鎖粒度處理。

### 決策 3：資料庫端相容性規則與容錯同義詞引擎（`fn_CheckCompatibility` / `sp_CheckCompatibilityCustom`）
- **Problem**：二手電腦零件／攝影／影音買家常輸入非正式縮寫（如 `4070ts`、`D5`、`7800X3D`、`機殼 35公分 850W`、`hd600`），且需支援免登入自訂文字檢查。
- **AI Suggestion**：把字串解析與比對規則直接寫在 Python router 中，減少資料庫負擔。
- **Verification & Critique**：若規則與縮寫表寫死在 Python，後續新增主板腳位或顯卡同義詞必須修改程式碼重啟服務，也偏離本專案「商業規則集中於資料庫」的核心特色。
- **Decision**：在 SQL 建立 [`SpecSynonym`](sql/01_tables.sql) 與 [`CompatibilityRule`](sql/01_tables.sql)，透過 `fn_CompactSpecToken`、`fn_NormalizeSpecToken`、`fn_ParseSpecNumber`、`fn_CanonicalizeSpecText`、`fn_CheckCompatibility` 與 `sp_CheckCompatibilityCustom` 完成跨語系單位換算與縮寫解析；再針對純唯讀重複運算於應用層搭配 `_compat_result_cache` 與共享記憶體相容槽加速（既保留後端 SQL 智慧特色，又兼顧 `483.75 ms` Max 效能）。

---

## 三、實測抓出 AI 答案錯誤與假設失效的 8 大關鍵案例（Review / Testing / Debugging）

> 簡報說明：**「尤其找出 AI 答案錯誤，說明理解與發現（測試、驗證）過程」**是 `ai.md` 最關鍵的加分重點。因此以下 8 項為本專案開發、壓測與容器化實測期間真實發現、驗證並修正的問題：

### 案例 1：SQL Server 禁止巢狀 `INSERT ... EXEC` 導致批次結標失敗（Msg 8164）
- **AI 初版錯誤**：`sp_CloseExpiredAuctions` 迴圈內使用 `INSERT INTO @Closed EXEC dbo.sp_CloseAuction @aid`，導致被其他程序呼叫或外層接收結果集時觸發 `Msg 8164: An INSERT EXEC statement cannot be nested`。
- **驗證與修正**：抽離內部無結果集預存程序 `dbo.usp_CloseAuction`，改以 `@Result varchar(10) OUTPUT` 回傳狀態；對外 `sp_CloseAuction` 與背景 `sp_CloseExpiredAuctions` 共用 `usp_CloseAuction`，徹底消除巢狀 `INSERT ... EXEC` 限制。

### 案例 2：Go 版 `sqlcmd v1.10.0` 與 Windows Batch CP950 編碼衝突
- **現象與誤判**：AI 初版 [`CreateAuctionDB.bat`](sql/CreateAuctionDB.bat) 套用舊版 MSSQL 工具參數 `sqlcmd -f 65001` 並以無 BOM UTF-8 輸出中文提示；實際在 Windows Terminal 執行失敗（新版 Go-based `sqlcmd` 回報 `Code page 65001 is not supported`，`.bat` 中文在 CP950 下吃字錯亂）。
- **修正方案**：移除 `-f 65001`、所有 `.sql` 統一存為 **UTF-8 with BOM** 供 `sqlcmd` 與 SSMS 自動識別，`.bat` 改為穩定的輸出格式並補建跨平台 [`scripts/init_db.py`](scripts/init_db.py)。

### 案例 3：使用者實測揭露相容性引擎 3 項邏輯盲點（GPU 提示／無適用規則／缺漏晶片組），SQL雙向資料比對規則
- **人工實測抓出的問題**：
  1. AI 最初把「RTX 4070 Ti SUPER」關鍵字直接比對到 `gpu_length_mm`／`gpu_recommended_psu_w` 並判定相符；**實際上各廠牌非公版顯卡長度與瓦數差異極大，不應直接帶入相符**；
  2. 針對完全不相干的器材（如在 `4070ts` 商品輸入相機機身 `A7CR`），選用已存設備正常顯示 `無適用規則`，但**自訂輸入卻誤判為 `資料不足`**；
  3. 實測 `7800X3D` 輸入 `B850` 出現 `無適用規則`（輸入 `Z890` 正常顯示 `不相容`），追查發現 `SpecSynonym` 缺少 AM5 新晶片組（`B850`／`X870`）及多組常見社群縮寫（`D4`、`4070s`、`4070ts`、`PCIe` 全兼容處理）。
- **修正與回歸測試**：在 `sp_CheckCompatibilityCustom` 導入 `MatchType = N'顯卡僅提示'`（僅顯示黃字提醒輸入實測尺寸/瓦數，不影響判定），對無共同適配規則統一回傳 `無適用規則`、預設顯卡支援 `PCIe x16`、補齊同義詞資料庫並寫入 `tests/test_auction_rules.py` 四項專屬回歸測試鎖定行為。

### 案例 4：截標前取時間競態 & 種子已結標時間戳異常
- **發現過程**：壓測腳本進行高併發結標測試（`D1`）時發現：若在 `SELECT ... WITH (UPDLOCK, HOLDLOCK)` **之前** 先呼叫 `SYSUTCDATETIME()`，當執行緒排隊等鎖超過幾百毫秒後才拿到鎖，拿到的舊時間戳可能導致「其實已到期或已在視窗外」卻被當成更早時間寫入（反之亦然）；另於壓測隔離檢核時發現 `05_seed.sql` 既有已結標展示品 `BidTime` 過近造成時間一致性檢查誤判。
- **修正**：[`sp_PlaceBid`](sql/03_procedures.sql) 與 `usp_CloseAuction` 一律在**取得 `(UPDLOCK, HOLDLOCK)` 鎖之後**才擷取 `SET @now = SYSUTCDATETIME()`（Commit `c484763`），並於 `78ce357` 修正展示種子歷史時間與壓測代理設定。

### 案例 5：Windows `ProactorEventLoop` 下 `httpx.AsyncClient` 大量短連線鎖死
- **現象**：設計 500 路同步搶標壓測（`D4b`）時，AI 初版使用 `httpx.AsyncClient` 在單一事件迴圈內同時開啟 500 條連線，在 Windows 上造成 socket/ephemeral port 阻塞與連線逾時。
- **修正**：改為預熱 Keep-Alive `http.client` 連線池搭配多進程（`--storm-procs 4`）與雙屏障（`pre_fire_hook + go_file`），確保跳價寫入後立即精準同時放出 500 / 16,000 筆 Keep-Alive 請求，使 `D4b` 偵測延遲由數秒縮短至 `60.0 ms`（Max `75 ms`）。

### 案例 6（Round 4 實測反例）：開啟 `timeBeginPeriod(1)` + `2ms` 批次窗口反致 `D4c` P50 惡化至 `172.52 ms`
- **AI 原假設**：Round 4 最初調校時，AI 建議在 Windows 啟用 `winmm.timeBeginPeriod(1)` 並把 `GroupCommitFailureBatcher` 設為 `flush_window_sec=0.002`、`max_concurrent_flushes=2`，認為縮短 sleep 粒度可降低延遲。
- **實測推翻假設**：實跑 16,000 筆 `D4c`（384 連線）時，吞吐不升反降至 `2,159.62 bids/s`、`P50 = 172.52 ms`（不及 Round 3 的 `112.97 ms`）。
- **資料庫實測歸因**：透過直接查詢 `AuctionDB_Perf` 中 `aid=1219` 依 `FailedAt` 分組的寫入批次大小，抓出真正原因：
  `distinct_batches = 617`, `total_rows = 15,998`, **`avg_batch = 25.93`, `median = 24`**（大量 `1, 2, 3, 4, 7` 筆的碎裂批次）！因為 `timeBeginPeriod(1)` 讓 `2ms` sleep 過早醒來，加上 `_flush_loop` 第二輪 `first_iter=False` 直接無等待送出微批次，導致 8 個 workers 不斷把極小批次交給 SQL Express 搶 `WRITELOG` 鎖；且 `sp_RecordBidFailuresBatch` 原 `WHERE EXISTS (SELECT 1 FROM @out ...)` 對無索引表變數重複掃描。
- **修正與實證**：改為**事件驅動 `asyncio.Event` 匯集**（`flush_window_sec=0.006, immediate_threshold=40, max_concurrent_flushes=1`）搭配 `sp_RecordBidFailuresBatch` 改寫為 `SELECT DISTINCT ... CROSS APPLY`，重跑後 `D4c` 一舉衝上 **`5,146.88 bids/s`**、**`P50 = 62.39 ms`**（`Max = 144.34 ms`）。

### 案例 7 併發測試（Round 4 實測反例）：單進程快取與 `AsyncSingleFlight` 仍出現 `4,029.60 ms` 冷啟動尖峰
- **AI 原假設**：只要啟動預載公開詳情/列表快取，並在 `/compatibility/custom` 加上 `AsyncSingleFlight`，5,000 VUs 就能壓低最大延遲。
- **實測推翻假設**：第一次 5,000 VUs 壓測雖平均吞吐達 `2,631 req/s`，但 Aggregated `Max` 卻爆出 **`4,029.60 ms`**（失敗於超越 R3 的 `2,641.99 ms`）。分析 `locust_stats_history.csv` 發現 20 支端點有 19 支表現優異，唯獨 `/api/auctions/[aid]/compatibility/custom` 在第 4–5 秒出現長尾；逐類別實測 `sp_CheckCompatibilityCustom` 更量測到**首次 SQL 計畫編譯高達 `655.21 ms`**（之後常態僅 `17.3 ms`）。
- **修正與實證**：於 `SharedGateHub` 擴充跨 8 Worker Lock-Free Seqlock **共享記憶體相容槽**（`512 × 4096B`）、於啟動期執行 1 次 `sp_CheckCompatibilityCustom` 預編譯 SQL 計畫＋預熱 4 條 ODBC 連線，並以 per-loop `asyncio.Semaphore(1)`＋共享記憶體雙重檢查序列化冷未命中。最終重跑全站 Max 降至 **`1,762.85 ms`**（相容端點 Max 由 `4,029.60 ms` 暴降至 **`483.75 ms`**）。

### 案例 8：Docker Compose 實機驗證前揪出 3 項組態地雷（基底標籤 / Cookie 變數名稱 / SQLEXPRESS 撞埠）
- **AI 初版潛在問題**：準備容器化設定與實機驗證前逐檔審查，發現 3 處環境細節瑕疵：
  1. `Dockerfile` 僅指定浮動標籤 `python:3.12-slim`，可能隨上游升級至 Debian 13 (`trixie`)，使微軟 `debian/${VERSION_ID}/prod.list` 找不到 `msodbcsql18` 套件；
  2. `docker-compose.yml` 寫入 `COOKIE_SECURE`，但 [`app/core/config.py`](app/core/config.py#L30) 實際讀取 **`AUTH_COOKIE_SECURE`**，若不修正於正式 HTTPS 部署將導致 Cookie `Secure` 旗標不生效；
  3. 容器固定映射 `"1433:1433"`，在已安裝本機 `MSSQL$SQLEXPRESS` 的 Windows 開發機會直接 TCP 1433 綁定失敗。
- **修正與實機驗證**：鎖定 `python:3.12-slim-bookworm`、統一改用 `AUTH_COOKIE_SECURE`、將宿主埠參數化為 `${MSSQL_HOST_PORT:-11433}:1433`（容器內部仍維持 `db:1433`），接著於 Docker Engine `29.10.2` / Compose `v5.8.1` 實跑 `up --build -d`，`db` → `db-init`（`00`–`05` 建庫與種子）→ `api` 全數 `healthy`，通過 `/api/health`、Web UI、`X-Total-Count` 分頁與 `HttpOnly` 登入測試，且重啟 `db` 後重跑 `db-init` 確實略過 `05_seed.sql` 保留既有 `19` 列分類資料。
- **同步人工審查成果**：另逐一盤點全系統 `35` 條路由（含 `public` 12 類方法共 46 項 API 能力）與文件一致性，刪去 `README.md` 誤列的不存在路由（`category/cid`、`auctionlist/sid`），並於 [`psql.md`](psql.md) 整理明確的可合併項目與應隔離之測試端點清單。

---

## 四、依據Moodle簡報提問 — Web Programming 提問完整回答

### Q1. 這支 API 為什麼使用 `POST`？
- **狀態改變（Non-idempotent Mutation）**：`POST /api/auctions/{aid}/bids`（新增出價、更新最高價並可能延長結標時間）、`POST /api/auctions`（建立拍賣）、`POST /api/auctions/{aid}/comments`（新增留言）皆會永久改變系統狀態，依 REST 語意不可使用應保持安全與冪等（Safe & Idempotent）的 `GET`。
- **複雜結構化輸入與避免敏感／長字串進 URL 日誌**：`POST /api/auctions/{aid}/compatibility/custom` 雖然屬唯讀判定，但需傳遞複合 JSON Body（`device_category_id`、`free_text` 最長 1000 字元、`specs` 陣列、`tolerance_pct`）；若強塞進 `GET` Query String 不但易觸及瀏覽器/Proxy URL 長度限制，也會把使用者輸入全文留在反向代理與伺服器 URL Access Log 中。相反地，單純依 ID 唯讀查詢（`/api/public/*`、`/api/auctions/{aid}/compatibility?device_id=...`）則保持使用 `GET` 以利語意清晰與邊緣快取。

### Q2. Authentication 流程怎麼走？
1. **註冊（`POST /api/auth/register`）**：驗證密碼強度與帳號格式 → 透過 `bcrypt.hashpw(..., gensalt())` 產生不可逆加鹽雜湊 → 呼叫 `sp_RegisterMember` 檢查帳號／Email 唯一性後寫入 `Member`（預設角色 `Member`）。
2. **登入（`POST /api/auth/login`）**：呼叫 `sp_GetMemberForLogin` 取出 `PasswordHash` 與 `Status` → 若為 `Suspended` 回傳 `403`；若密碼通過 `bcrypt.checkpw`（實測常數時間抗計時攻擊），呼叫 `sp_RecordLogin` 寫入 `AuditLog`，並以 `HS256` 簽發含有 `sub`（`MemberID`）、`acc`、`role`、`exp` 的 JWT，同時設定 `HttpOnly; SameSite=Lax` Cookie 與回傳 JSON Token。
3. **驗證與授權（`get_current_member` / `require_admin`）**：優先讀取 `access_token` Cookie，無則檢查 `Authorization: Bearer <token>` → 驗簽與檢查 `exp` → 透過 `sp_GetMemberByID`（並經短期 `_member_cache` 加速，管理員變更狀態／角色時主動 `invalidate_member_cache`）即時確認會員狀態仍為 `Active`；管理員路由再檢查 `RoleName == "Admin"`。
4. **登出（`POST /api/auth/logout`）**：刪除客戶端 `access_token` Cookie。

```mermaid
sequenceDiagram
    participant C as Client / Web UI
    participant MW as HyperEdge / SecHeaders MW
    participant Auth as routers/auth.py & security.py
    participant DB as SQL Server (sp_*)

    C->>Auth: POST /api/auth/login (account, password)
    Auth->>DB: EXEC sp_GetMemberForLogin
    DB-->>Auth: MemberID, PasswordHash, RoleName, Status
    Auth->>Auth: verify bcrypt + issue HS256 JWT
    Auth->>DB: EXEC sp_RecordLogin (AuditLog)
    Auth-->>C: 200 OK + Set-Cookie: access_token (HttpOnly, SameSite=Lax)

    C->>MW: POST /api/auctions/10/bids (Cookie or Bearer JWT)
    MW->>Auth: try_get_cached_active_member / get_current_member
    Auth-->>MW: Active Member dict (MemberID, RoleName)
    MW->>DB: FastGate / sp_PlaceBid -> 201 or 409
    MW-->>C: Response + Security Headers + X-Server-Time
```

### Q3. 為什麼選 JWT 而不是 Session？
- **無狀態橫向擴展（Stateless Multi-Worker Scaling）**：本專案在壓測與多核心佈署下同時啟動 **8 個獨立 Uvicorn workers**，若採傳統 Server-side Memory Session，所有 worker 必須共用集中式 Session Store（Redis 或每次請求查 `Session` DB 表）；JWT 把已簽章的 `MemberID` 與 `RoleName` 自帶於 Token 中，任何一個 worker 都可在本地端微秒級驗簽，[`HyperEdgeASGIMiddleware`](app/main.py) 更能在 `_jwt_cache` 命中時零資料庫往返直接放行高併發請求。
- **缺點（撤銷延遲）與本專案補強設計**：純 JWT 一旦簽發在 `exp` 到期前不易強制登出。因此我們：(1) 將 JWT 效期縮為較短的 `120` 分鐘且儲存在 `HttpOnly` Cookie；(2) `get_current_member` 不只驗 JWT 簽章，還向 `sp_GetMemberByID`（搭配短期 `TTLCache`）核對 `Status == 'Active'`，一旦管理員停權會員，[`admin.py`](app/routers/admin.py) 會同步呼叫 `invalidate_member_cache` 立即封鎖後續請求；(3) 對應《00 簡報》第 5 頁規範，若未來延長登入需求須導入 Refresh Token，絕不放在瀏覽器端，必採 **Server-side Refresh Store** 降低外洩長期冒用風險。

### Q4. 如果 DB 失敗會發生什麼？
- **寫入交易失敗 → 完整原子回滾**：所有寫入預存程序皆設定 `SET XACT_ABORT ON` 並以 `BEGIN TRY ... BEGIN TRAN ... COMMIT ... END TRY BEGIN CATCH IF @@TRANCOUNT > 0 ROLLBACK; THROW; END CATCH` 包覆，保證不會發生「已寫入 `Bid` 卻未更新 `Auction.CurrentPrice`」或「已改 `Sold` 卻未建 `Deal`」的半成品髒資料。
- **連線中斷／SQL 系統錯誤 → 安全遮罩 `500`**：在 [`app/core/db.py`](app/core/db.py) 中，`_translate()` 僅將預存程序主動丟出的 `50xxx` 商業規則代碼轉為對應 HTTP `400/403/404/409`；遇到資料庫斷線、逾時或系統錯誤時，`DEBUG=false`（預設與正式環境）僅在伺服器 log 記錄 `log.exception("Database error")`，對外統一回傳 `500 資料庫錯誤，請稍後再試`，絕不洩漏連線字串或資料表結構。
- **批次非同步匯集失敗傳播**：在 `GroupCommitFailureBatcher._flush_loop` 若 SQL Server 拋出例外，會針對該批次內所有等待中的請求逐一呼叫 `fut.set_exception(exc)`，絕不吞錯或讓請求永遠掛死。

### Q5. 這裡可能有哪些 Security 問題？如何防護？
| 威脅類別（STRIDE / OWASP API Top 10） | 潛在風險 | 本專案具體防禦措施與對應測試 |
| :--- | :--- | :--- |
| **SQL Injection** | 使用者輸入被拼進 SQL | 100% 參數化查詢 + `_IDENT` 正規式 + 公開 API `method > arg > type` 三層白名單 + `api_role` 零表權限（[`test_sql_injection_is_rejected`](tests/test_security.py)、`test_method_and_arg_whitelist`） |
| **BOLA / 水平越權** | 竄改 `aid`/`device_id`/`mid` 偷看或刪除他人資料 | `/api/me/*` 只信任 JWT 解析出的 `MemberID`；`sp_DeleteDevice` / `sp_CheckCompatibility` 強制驗證 `OwnerMemberID = @MemberID`（`test_bola_cannot_use_other_members_device`、`test_seller_cannot_bid_own_item`） |
| **BFLA / 權限提升 & 測試品洩漏** | 一般會員呼叫管理端點或偷看隱藏測試商品 | `require_admin` RBAC 檢查 + `IsTest=1` 測試品於 View/SP/快取/邊緣層全面阻斷非 Admin 存取（`test_member_cannot_call_admin_api`、`test_test_item_only_admin_and_bidding_paused`） |
| **敏感資料暴露** | 洩漏 `PasswordHash`、`ReservePrice`、出價帳號 | `vd_*` View 主動排除密碼並將底價轉為布林值 `HasReserve`/`ReserveMet`、遮罩出價帳號；500 錯誤不露 stack trace（`test_public_view_does_not_leak_sensitive_columns`） |
| **XSS / CSRF / Clickjacking / Cache 殘留** | 竊取 Token、偽造跨站表單、嵌入 iframe | `HttpOnly` + `SameSite=Lax` Cookie、受限 `CORS_ORIGINS`、[`SecurityHeadersASGIMiddleware`](app/main.py) 強制設定 `nosniff`、`X-Frame-Options: DENY`、`no-store` |
| **不可否認性（Repudiation）** | 惡意棄標或刷單抵賴 | `AuditLog` 與 `BidFailureLog` 記錄操作者、`ClientIP` 與毫秒時間戳；棄標公開累計於 `vd_member_credit` |
| **尚待補強之營運風險** | 暴力破解與外部圖片連結濫用 | 上線前須於前置反向代理補齊 Rate Limiting、`AUTH_COOKIE_SECURE=true` 與 S3/MinIO 圖片實體檢查 |

### Q6. 如何錯誤處理？
採用「**三層統一結構化錯誤處理模型**」：
1. **格式輸入層（422 Unprocessable Entity）**：[`main.py`](app/main.py) 的 `validation_error_handler` 將 Pydantic 驗證錯誤收斂為 `{"detail": "輸入資料格式錯誤", "errors": [...]}`。
2. **商業規則層（400 / 401 / 403 / 404 / 409）**：無論由 FastAPI 路由丟出 `AppError(status, msg, data)` 或由 SQL Server 預存程序 `THROW 50409, N'...', 1`，最終均通過統一 Handler 輸出一致 JSON；特別是在大幅跳價搶標失敗時，回傳 **`HTTP 409`** 並附帶 `code: "OUTBID_RAPID_JUMP"`、`outbid_by_rapid_jump`、`prev_bid_delta_ms`、`price_jump_amount`、`user_failure_count`、`latest_auction`，讓前端立即更新最高價而不需重整頁面。
3. **系統預期外例外（500 Internal Server Error）**：全域 `unhandled_error_handler` 只在伺服端記錄完整 Stack Trace，對外只回傳通用安全訊息。

### Q7. 系統模組與架構為何這樣設計？
本系統採「**雙邊界分層架構**」：**資料庫守住強一致與最小權限底線，應用邊緣層吸收高併發唯讀與確定失敗寫入**，同時維持各模組單一職責與可測試性：

```mermaid
flowchart TD
    UI["Web UI /壓測客戶端 (web/, Locust)"] --> MW1["SecurityHeaders + HyperEdge ASGI MW (app/main.py)"]
    MW1 -- "未登入快取命中 (GET /public/*, compat/custom) 或快速秒拒 (/bids)" --> UI
    MW1 -- "Cache Miss / 寫入交易 / 管理操作" --> R["FastAPI Routers (public, auth, me, auctions, deals, admin)"]
    R --> S["Pydantic Schemas (schemas.py)"]
    S --> C["Core Layer: db.py / security.py / cache.py (SingleFlight) / bid_gate.py / shm_gate.py"]
    C -- "100% 參數化 + ODBC 連線池" --> DBRole["SQL Server 2022 (api_role / auction_api 零表權限)"]
    DBRole --> V["21 個 vd_* Views (唯讀查詢與欄位遮罩)"]
    DBRole --> SP["27 個 sp_* SP + 5 fn_* (UPDLOCK 交易 / 相容規則引擎 / 批次寫入)"]
```

- **模組切分理由**：
  - `app/routers/` 依權限邊界拆分（完全公開 `public`、認證 `auth`、本人 `me`、需驗證商業操作 `auctions`/`deals`、高權限 `admin`），大幅降低誤漏權限檢查的機率；
  - `app/core/` 隔離跨切面基礎設施（DB 封裝與錯誤翻譯、JWT/bcrypt、SingleFlight 快取、跨 Worker 共享記憶體與 Group Commit 寫入器），讓業務路由保持精簡可讀；
  - `sql/` 依生命週期與安全職責拆成 6 檔，可獨立重播升級而不影響資料。

### Q8. 如何佈署與架站維護，並符合資安需求？
1. **容器化與執行環境隔離**：透過 [`Dockerfile`](Dockerfile) 與 [`docker-compose.yml`](docker-compose.yml) 將 SQL Server（搭配 `mssql_data` volume 持久化）、冪等初始化腳本 [`scripts/init_db.py`](scripts/init_db.py) 與 FastAPI API 容器編排在一起，容器內強制以非 root 使用者 `appuser` 執行，且關閉 `--reload` 與 `DEBUG=false`。
2. **機密與最小權限控管**：應用程式只使用低權限 `auction_api` 帳號連庫（CI/部署僅在 `init_db` 階段短暫使用管理帳號建庫，API 本身永不持有 `sa` 密碼）；所有密鑰透由 `.env` 或雲端 Secret Manager 注入，並於啟動 HTTPS/TLS 反向代理（Nginx / Caddy）後開啟 `AUTH_COOKIE_SECURE=true`。
3. **多工背景排程分離與 CI 守護**：多 worker 佈署時僅開啟單一節點 `ENABLE_CLOSE_JOB=true` 執行 `sp_CloseExpiredAuctions`，避免重複輪詢；每次提交由 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 自動在真實 SQL Server 容器跑完 22 項測試；資料維護除透過 `BACKUP DATABASE` 線上手工／排程備份外，亦理解《TravelTest》課程提及停機備份 `.mdf/.ldf` 時必須先 `net stop mssqlserver` 或 `sp_detach_db` 才能安全複製資料庫檔案的原理。

### Q9. 為什麼這裡需要 Foreign Key？
- 外鍵是由資料庫引擎強制執行的**參照完整性（Referential Integrity）鎖鍊**，不因前端繞過、腳本手動修復或平行 API 請求而遭破壞：
  - `Auction.ItemID → Item` 確保每場拍賣必有對應商品與分類；
  - `Bid.AuctionID → Auction` 與 `Auction.HighestBidID → Bid` 確保最高出價指標永遠指向真正屬於該拍賣的出價紀錄；
  - `Deal.AuctionID / WinningBidID / BuyerID` 確保每筆成交單必可追溯至唯一得標出價與買家；
  - `Category.ParentCategoryID → Category` 與 `ItemSpec.SpecKey → SpecDefinition` 確保分類樹與規格鍵值不產生無效孤兒參照；
  - 搭配應用程式級檢核與預存程序先查後寫，即使在 `16,000` 筆併發搶標測試後以 `sp_VerifyPerfInvariants` 全庫審計，外鍵與業務一致性仍為 `0` 誤差。

### Q10. 為什麼拆成這 19 個 Table？（正規化與刻意反正規化取捨）
- **1NF–3NF 消除冗餘與更新異常**：
  1. **`Item` 與 `Auction` 分離**：一件商品未來若流標 (`Unsold`) 或取消後可重新上架拍賣（透過過濾唯一索引 `UX_Auction_Item_Active ON (ItemID) WHERE Status='Active'` 確保同一商品同時只能有一場進行中拍賣），商品基本規格與圖片不需重複複製；
  2. **動態規格 EAV（`SpecDefinition`, `CategorySpec`, `ItemSpec`, `DeviceSpec`）**：跨電腦／影音／攝影領域各有完全不同屬性（腳位、瓦數、卡長、歐姆數、接環），拆表設計使系統新增分類與規格完全不必頻繁 `ALTER TABLE`；
  3. **知識庫與稽核獨立（`SpecSynonym`, `CompatibilityRule`, `AuditLog`, `BidFailureLog`, `Report`）**：讓同義詞擴充（如 `B850`、`4070ts`）資料驅動化，並將不可變稽核／失標流水獨立 append-only 存放。
- **效能驅動之「刻意反正規化」**：
  - 在 `Auction` 表刻意冗餘儲存 `CurrentPrice`、`HighestBidID`、`BidCount`、`CommentCount`、`LastBidTime`、`WindowBasePrice`、`WindowStartTime`。原因是前台清單頁每次顯示 200 筆商品時，若每次都對 `Bid` 與 `AuctionComment` 做 `COUNT`/`MAX` 聚合會造成嚴重效能衰退；所有反正規化欄位均鎖定僅由 `sp_PlaceBid` / `sp_AddComment` 在同一個交易內原子更新，並有 `sp_VerifyPerfInvariants` 保證 Zero Drift（`BidCountMismatch = 0`, `CommentCountMismatch = 0`, `PriceMismatch = 0`）。

### Q11. ER Model 似乎太複雜，有更好理解的設計方式嗎？
有！我們延續課程 `TravelTest` **僅用 4 張表（`Class` / `Inheritance` / `Object` / `CO`）就建立樹狀入口網站**的抽象精神，先依 **Domain（領域邊界）將 19 張表切分成 4 個核心子模組**，口頭講解與新成員接手時即可從「骨幹 → 分支」秒懂，不必一次盯著 19 張表的連線：

```mermaid
flowchart LR
    D1["1. 核心交易域 (Member, Role, Item, Auction, Bid, Deal)"] --> D2["2. 分類與動態規格域 (承襲 TravelTest Class 樹: Category, SpecDefinition, CategorySpec, ItemSpec)"]
    D1 --> D3["3. 相容性規則引擎域 (MemberDevice, DeviceSpec, CompatibilityRule, SpecSynonym)"]
    D1 --> D4["4. 審核互動與稽核域 (ItemImage, AuctionComment, Report, AuditLog, BidFailureLog)"]
```

- 更詳細的實體關聯與處理報表另整理解析於課程 ER/EER 獨立設計文件（未入專案目錄）。

### Q12. 這個 Index 為什麼這樣建？（[`sql/01_tables.sql`](sql/01_tables.sql) 15 條索引總覽）
建立索引不是越多越好（會拖慢 `INSERT`/`UPDATE`），本專案每條索引皆對應實際高頻查詢路徑的 **前導鍵（Leading Key）+ 過濾條件（Filtered）+ `INCLUDE` 覆蓋欄位（消滅 Key Lookup）**：

| 索引名稱（所在表） | 索引鍵與策略 | 解決的真實效能問題 |
| :--- | :--- | :--- |
| `UX_Auction_Item_Active` (`Auction`) | `(ItemID) WHERE Status = 'Active'` | **資料庫層級強制不變量**：同商品僅能有一場進行中拍賣，比寫入觸發器或程式鎖更乾淨高效 |
| `IX_Auction_Status_Paused_EndTime` (`Auction`) | `(Status, BiddingPaused, EndTime) INCLUDE (ItemID, StartPrice, CurrentPrice, ...)` | 專為首頁清單預設查詢（進行中 + 未暫停 + 依剩餘時間排序）打造之**覆蓋索引**，免回表直接產出列表與排序 |
| `IX_Auction_ItemID` (`Auction`) | `(ItemID) INCLUDE (...)` | 加快依 `ItemID` 反查拍賣與與 `Item` JOIN 速度 |
| `IX_Auction_Status_EndTime` (`Auction`) | `(Status, EndTime)` | 供背景排程 `sp_CloseExpiredAuctions` 秒找所有 `Status='Active' AND EndTime <= SYSUTCDATETIME()` 到期標 |
| `IX_Item_Category_IsTest` (`Item`) | `(CategoryID, IsTest) INCLUDE (SellerID, Title, ItemCondition)` | 分類頁過濾測試品（`IsTest=0`）免回表直接取得商品標題、賣家與品況 |
| `IX_ItemImage_Approved_Cover` (`ItemImage`) | `(ItemID, SortOrder, ImageID) INCLUDE (ImageURL) WHERE ReviewStatus = 'Approved'` | **過濾覆蓋索引**：排除所有 `Pending`/`Rejected` 圖片，只對核准圖建微型 B-Tree 取第一張封面 |
| `IX_ItemImage_Item_Review` (`ItemImage`) | `(ItemID, ReviewStatus, SortOrder, ImageID) INCLUDE (ImageURL)` | 支援 `/api/admin/images/pending` 與商品圖列表快速查詢 |
| `IX_Bid_Auction_BidTime` (`Bid`)、`IX_Bid_Bidder` (`Bid`) | 分別覆蓋單場出價歷史排序與會員「我的出價」查詢（另對 `(AuctionID, Amount)` 建 `UNIQUE` 防同金額衝突） | 單場出價查驗 `Bid` 僅需 `2` 次 logical reads，且強制同一拍賣金額不可重複 |
| `IX_AuctionComment_Auction` (`AuctionComment`) | `(AuctionID, CreatedAt)` | 拍賣詳情留言串依時間序快速讀取 |
| `IX_AuditLog_Target` (`AuditLog`) | `(TargetType, TargetID)` | 依拍賣／交易對象反查稽核軌跡 |
| `IX_SpecSynonym_SpecKey_Cover` / `IX_SpecSynonym_CatHint_Cover` (`SpecSynonym`) | 覆蓋 `CanonicalValue, Keyword, CategoryHintID, MatchType` | 大幅加速 `sp_CheckCompatibilityCustom` 解析縮寫時之查表 |
| `IX_BidFailureLog_Auction_Bidder` / `IX_BidFailureLog_Bidder_Time` (`BidFailureLog`) | `(AuctionID, BidderID, FailedAt DESC)` / `(BidderID, FailedAt DESC)` | 讓 `sp_RecordBidFailuresBatch` 提交後計數與 `GET /api/me/bid-failures` 精準 Index Seek |

> **實證對照**：未補齊覆蓋索引前（`perf-baseline`），`vd_auctionlist` 平均高達 `6,412 ms`、灌入 1,200 筆資料需 `37s`；補上索引後灌入時間直接降至 `22–25s`，且 `vd_auctionlist` 單次執行時間降至 `13 ms`（`Worktable = 0`）。

### Q13. Transaction 如何設計？Why？
1. **資料庫層開啟 `READ_COMMITTED_SNAPSHOT ON`（[`00_create_database.sql`](sql/00_create_database.sql)）**：啟用行版本控制（RCSI / MVCC）——高頻瀏覽列表頁讀取的是已提交快照，**不會與寫入中的 `sp_PlaceBid` 互相阻塞**。
2. **極短臨界區悲觀鎖 + 鎖後取時（`sp_PlaceBid`、`usp_CloseAuction`）**：交易開啟前先做 Lock-Free 價格／狀態預檢，確定可能成交或延標才進 `BEGIN TRAN` 對單一 `Auction` 列加上 `WITH (UPDLOCK, HOLDLOCK)`（行級互斥序列排隊，不鎖其他商品），並在拿鎖之後才取 `@now = SYSUTCDATETIME()`，確保截標判定與延標計算絕無逾期競態；全過程搭配 `SET XACT_ABORT ON` 遇錯即全額回滾。
3. **Group Commit Batch 寫入（`sp_RecordBidFailuresBatch`）**：高併發失標記錄不在請求執行緒單筆逐次開關交易，而透過 `GroupCommitFailureBatcher` 透過事件匯集成 40–500 筆在單一 `BEGIN TRAN ... MERGE ... OUTPUT ... COMMIT` 提交，再於 `COMMIT` 之後用 `WITH (NOLOCK)` 讀取各自累計失敗次數，將 `WRITELOG` 次數降低數十倍並達成 **`5,146.88 bids/s`** 實測寫入。

### Q14. Query Optimizer 可能怎麼執行？
我們在專案中實際依據執行計畫特性做了三個優化：
1. **Eliminating Key Lookup（覆蓋索引效應）**：`vd_auctionlist` 若只建 `(Status, EndTime)`，Optimizer 針對每筆符合列仍須回到 Clustered Index 找 `CurrentPrice`、`BidCount` 等欄位（當筆數多時 Optimizer 甚至會放棄索引改走全表 `Clustered Index Scan`）；透過 `INCLUDE` 把顯示欄位全數納入葉節點，讓 Optimizer 改走純 `Index Seek` 且免 Sort（`Worktable = 0`）。
2. **避免表變數缺統計導致的巢狀掃描（`CROSS APPLY` 重構）**：在 `sp_RecordBidFailuresBatch` 原本使用 `WHERE EXISTS (SELECT 1 FROM @out ...)`，因 `@out` 表變數缺少 `(AuctionID, BidderID)` 索引且預估基數偏低，Optimizer 可能對大量重複 user-auction pair 重複掃描；改寫成先 `SELECT DISTINCT AuctionID, BidderID FROM @out` 再 `CROSS APPLY` 單組查找 `BidFailureLog` 後，優化器精確針對唯一鍵值對走 `IX_BidFailureLog_Auction_Bidder` Seek。
3. **消除迴圈內純量 UDF 阻礙與計畫編譯重用**：SQL Server 若在 `WHERE/EXISTS` 對欄位重複呼叫 `dbo.fn_CompactSpecToken(T.Tok)` 會強制每列逐次執行並壓抑平行化；在 `0580fe0`（`perf-2000vu-opt`）與 `perf-r4` 中，我們先在 `@tokens` 物化預計算一次，並於 Uvicorn 啟動預熱階段執行 1 次 `sp_CheckCompatibilityCustom` 提前編譯並快取 Execution Plan（消除首筆 `655.21 ms` 編譯尖峰，之後常態僅 `17.3 ms`）。

### Q15. `EXPLAIN ANALYZE` 結果代表什麼？（含本機 `STATISTICS IO/TIME` 實證對照）
- **PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` 關鍵指標解讀**：
  - **節點運算子**：`Seq Scan`（全表循序掃描，大表出現時常為缺索引或 `LIKE '%...'` 警訊）vs `Index Scan` vs **`Index Only Scan`**（僅讀索引即取得所有欄位，等同 SQL Server 覆蓋索引）；Join 方式分為 `Nested Loop`（適合小集合配索引）、`Hash Join`（中大表無序連接）、`Merge Join`（雙邊已排序連接）。
  - **`cost=startup..total rows=est width=B`**：最佳化器執行前的**預估**成本與列數。
  - **`actual time=first..last rows=act loops=n`**：實際執行耗時（單位 ms；注意若 `loops > 1` 總時間為 `last × loops`）。當 `rows=est` 與 `rows=act` 相差 10 倍以上，代表需要 `ANALYZE` 更新統計資訊以防誤選執行計畫。
  - **`Buffers: shared hit=... read=... temp read/written=...`**：`hit` 代表命中記憶體 Shared Buffers、`read` 代表真去讀磁碟（越低越好），出現 `temp written` 或 `Sort Method: external merge Disk` 代表記憶體不足產生磁碟溢寫（對應 SQL Server `Worktable` reads）。
- **本專案實機等效驗證（`AuctionDB_Perf` 執行 `SET STATISTICS IO, TIME ON`）**：
  - `vd_auctionlist`（`Active`, `EndTime`, `TOP 200`）：`Worktable logical reads = 0`、`Auction = 21`、`Item = 80`、`Category = 4`，`CPU time = 0 ms, elapsed time = 13 ms`；
  - `vd_bidhistory`（`aid = 1, Amount DESC`）：`Bid = 2`、`Auction = 2`，`CPU time = 0 ms, elapsed time = 1 ms`。
  → 直接證明兩條高頻查詢皆已達到極低邏輯讀取、零 Sort 暫存溢寫的覆蓋索引效率。

### Q16. DB 放大到幾億筆資料，效能會有何問題？如何演進？
當資料量由目前千筆測試庫成長至**數億筆 `Bid` / `AuditLog` / `BidFailureLog` 與千萬級商品**時，會面臨 5 大瓶頸與對應解法：
1. **單機硬體與 Express 授權天花板**：SQL Express 上限 4 核心 / 1.41 GB Buffer Pool / 10 GB DB 大小，億級資料將無法塞入記憶體引發海量磁碟 I/O → **解法**：遷移至 PostgreSQL 主從叢集或 SQL Server Enterprise，搭配 Read Replica 分流只讀查詢。
2. **B-Tree 深度增加與頁分裂／`PAGELATCH_EX` 熱點**：單表持續億級 `IDENTITY` 插入尾頁容易形成閂鎖爭奪 → **解法**：依時間範圍（如按月）實作 **Table Partitioning（資料表分區）**，把歷史已結標明細／稽核日誌切至冷分區或歸檔庫，熱工作集永遠留在最新分區 B-Tree 中。
3. **深分頁（Deep `OFFSET ... FETCH`）退化**：翻到第 10,000 頁時資料庫仍須掃過前面 200 萬筆並丟棄 → **解法**：從 `OFFSET` 改採 **Keyset Pagination（基於 `(EndTime, AuctionID)` Seek Cursor）**，不管第幾頁皆為 O(log N)。
4. **單一交易日誌（WAL / `.ldf` `WRITELOG`）與單表鎖瓶頸**：每秒數萬筆競標或失標寫入無法靠單顆硬碟 WAL 承受 → **解法**（如 [`docs/perf_log.md`](docs/perf_log.md) 第 5.7 節規劃）：將價格閘道與版本號由單機 [`shm_gate.py`](app/core/shm_gate.py) 升級為 **依 `AuctionID` 分片之 Redis Cluster（Lua script）**；極少數創高價出價依 `AuctionID` Hash Sharding 寫入對應資料庫分片，大量確定失敗的出價透過 **Kafka / Partitioned Queue + Batch Consumers** 寫入 `BidFailureLog`。
5. **模糊搜尋 `LIKE '%...%'` 全表掃描**：在千萬商品上全表掃描將瞬間癱瘓 DB → **解法**：改用 **PostgreSQL `tsvector` + GIN 索引**、SQL Server Full-Text Search 或同步至 Elasticsearch / Meilisearch 專屬搜尋引擎。

---

## 五、完整測試與四輪壓測演進總覽

- **自動化整合測試（`python -m pytest -v -p no:logging`）**：涵蓋 30 執行緒同時搶標一致性、防狙擊延標上限、結標視窗競態、毫秒級跳價失敗持久化、軟隱藏留言不吃總數、分頁搜尋與上限防護（`X-Total-Count` & `422`）、四大相容性引擎規則，以及多項 OWASP/STRIDE 資安防線、合併管理與分類樹計數測試。
- **效能壓測演進總結（同機 `AuctionDB_Perf` 隔離環境，詳細端點明細見 [`docs/perf_log.md`](docs/perf_log.md)）**：

| 里程碑（Git Tag） | Locust 模式與併發 | 平均吞吐 (`RPS`) | P50 / P99 / Max 延遲 | 熱門搶標風暴 `D4c` | 失敗率 & 8 項 DB 不變量 |
| :--- | :--- | ---: | :--- | :--- | :--- |
| **`perf-baseline`** (`8a12941`) | 800 VUs (1 worker) | `89.68 req/s` | `6,900` / `9,000` / `12,889.67 ms` | — | `0%` fails / 全數 `0` |
| **`perf-after`** (`f14060b`) | 800 VUs (4 workers + 覆蓋索引 + 短快取) | `306.05 req/s` | `570` / `1,700` / `2,462.66 ms` | — | `0%` fails / 全數 `0` |
| **`perf-2000vu-opt`** (`0580fe0`) | 2,000 VUs (`500` in-flight, 8 workers) | `1,137.69 req/s` | `7.0` / `120.0` / `326.07 ms` | — | `0%` fails / 全數 `0` |
| **`perf-r1`** (`0bbba39`) | 2,000 VUs (`hyper 10:1`, `500` in-flight) | `1,129.73 req/s` | `380` / `710` / `11,153.91 ms` | `2,000` 筆：`1,569.56 bids/s` (P50 `107.01 ms`) | `0%` fails / 全數 `0` |
| **`perf-r2`** (`471d7de`) | 2,000 VUs (`hyper 10:1`, SHM Hub + 直連) | `1,244.47 req/s` | `300` / `980` / `2,927.41 ms` | `5,000` 筆：`1,897.82 bids/s` (P50 `91.99 ms`) | `0%` fails / 全數 `0` |
| **`perf-r3`** (`aa59bfc`) | 2,000 VUs (`hyper 10:1`, HyperEdge) | `1,742.75 req/s` | `220` / `500` / `2,641.99 ms` | `10,000` 筆：`1,860.17 bids/s` (P50 `112.97 ms`) | `0%` fails / 全數 `0` |
| **`perf-r4`** (`5b00fc9`) | **5,000 VUs (`hyper 10:1`, `600` in-flight + 預熱 + SHM 相容 + 事件批次)** | **`2,623.75 req/s`** (Peak `3,166.80`) | **`200` / `350` / `1,762.85 ms`** | **`16,000` 筆 (`4 procs`)：`5,146.88 bids/s` (P50 `62.39`, Max `144.34 ms`)** | **`0%` fails / 全數 `0` / `uvicorn.log = 0 B`** |

---

## 六、個人工程心得

1. **AI 是加速器，測試與真實量測才是裁判**：本次開發中最有價值的成長不在於讓 AI 一次產出幾千行程式，而是在「實測 `7800X3D + B850`」、「設計 `D1–D4c` 併發地獄情境」、「用 `FailedAt` 抓出 `2ms` 視窗碎裂批次」與「抓出 `sp_CheckCompatibilityCustom` 655ms 首次計畫編譯」這幾次關鍵轉折中，用數據驗證並親手推翻了原本看起來合理的 AI 設計假設。
2. **從資料庫觀點設計 Web 系統**：透過結合 `TravelTest` 課程核心的資料庫安全邊界（Views/SP + 最小權限 `api_role`）與現代後端高效能機制（Async SingleFlight、SharedMemory Seqlock、Group Commit、覆蓋索引與 CI 容器化），能清楚交代每一層「為什麼這樣拆、壞掉時怎麼回滾、放大到億級資料時下一步改哪裡」。
