# 競標交易平台（電腦零件・影音設備・攝影器材）

[![CI (FastAPI + SQL Server pytest)](https://github.com/113321077-NCNU-tw/ncnu113321077-FastAPI-SQL/actions/workflows/ci.yml/badge.svg)](https://github.com/113321077-NCNU-tw/ncnu113321077-FastAPI-SQL/actions/workflows/ci.yml)

- **學號**：`113321077`
- **技術架構**：以 **SQL Server 2022 Express（19 張表 / 15 條索引 / 21 個 `vd_*` Views / 29 個 Stored Procedures / 5 個 Functions / `api_role` 最小權限）** 搭配 **FastAPI + 純 ASGI 高併發邊緣層（`HyperEdge` / `SharedGateHub` / `AsyncSingleFlight`）+ 原生 Web Demo UI** 實作。

- **系統定位**：專注於二手電腦零件、影音設備、攝影器材之公開透明競標與器材相容性檢查，**暫不納入金流與物流系統**（結標後以 `Deal` 履約／棄標紀錄與會員信用統計追蹤）。

---

## 一、五大核心問題與系統對應設計

| 核心問題 | 資料庫與後端解決方案 |
|---|---|
| **1. 如何分類與管理不同類型的商品？** | 承襲 `TravelTest` 樹狀概念，採自參照階層分類表 `Category` + 遞迴 CTE 檢視表 [`vd_categorytree`](sql/02_views.sql) + 動態規格 `SpecDefinition` / `CategorySpec` / `ItemSpec`。二手商品強制填寫 `OriginalBrand`、`OriginalModel`、`OriginalURL`（須為 `http/https`）並於 [`sp_CreateAuction`](sql/03_procedures.sql) 驗證分類必填規格；圖片預設 `Pending` 須經管理員審核通過才於 [`vd_itemimage`](sql/02_views.sql) 公開。 |
| **2. 如何記錄一場競標中的所有出價與留言？** | `Bid` 表完整記錄每筆有效出價與毫秒時間戳 (`datetime2(3)`)，由 [`vd_bidhistory`](sql/02_views.sql) 遮罩買家帳號後公開；`BidFailureLog` 記錄被超越／跳價搶標失敗；`AuctionComment` 採軟隱藏不刪除（`IsHidden=1` 時於 [`vd_comment`](sql/02_views.sql) 顯示管理員隱藏提示並維持總數一致）。 |
| **3. 如何讓會員查詢自己刊登或參與的競標？** | 建立專屬檢視表 [`vd_my_listing`](sql/02_views.sql)、[`vd_my_bidding`](sql/02_views.sql)、[`vd_my_bid_failure`](sql/02_views.sql)、[`vd_my_deal`](sql/02_views.sql)、[`vd_my_device`](sql/02_views.sql)，並於 [`app/routers/me.py`](app/routers/me.py) 由後端驗證之 JWT `MemberID` 綁定查詢，防止水平越權（BOLA）。 |
| **4. 如何在多人同時操作時維持資料正確與一致？** | [`sp_PlaceBid`](sql/03_procedures.sql) 於交易內先做 Lock-Free 價格預檢，再以 `WITH (UPDLOCK, HOLDLOCK)` 鎖定該筆 `Auction` 列，防止併發搶標競爭條件（Race Condition）；結標前 `ExtendWindowSec` 秒內出價自動觸發**防狙擊延標**；[`usp_CloseAuction`](sql/03_procedures.sql) 原子化判定 `Sold` / `Unsold`（含隱藏底價 `ReservePrice`）。高併發期間搭配 `AuctionPriceGate`、`SharedGateHub` 與事件驅動 `GroupCommitFailureBatcher` (`sp_RecordBidFailuresBatch`) 吸收確定失敗寫入，仍維持 1:1 ACID 失敗記錄。 |
| **5. 如何限制使用者只能執行被授權的操作？** | 資料庫層 [`04_security.sql`](sql/04_security.sql) 建立 `auction_api`（隸屬 `api_role`），**零資料表直接讀寫權限**，僅 `GRANT SELECT` 於 21 個 `vd_*` 及 `GRANT EXECUTE` 於 27 個對外 `sp_*`（內部 `usp_*` 不授權）；API 層實作 `bcrypt` 雜湊、`HttpOnly` JWT Cookie、RBAC、`IsTest` 測試品管理員隔離、以及公開查詢 `method > arg > type checking` 三層白名單。 |
| **★ AI 建議功能：器材相容性檢查** | 建立商品規格 (`ItemSpec`)、會員現有設備 (`MemberDevice` / `DeviceSpec`)、雙向規則 (`CompatibilityRule`) 與多語系／同義詞知識庫 (`SpecSynonym`)；支援已存設備 [`sp_CheckCompatibility`](sql/03_procedures.sql) (`fn_CheckCompatibility`) 及免登入自訂容錯關鍵字檢查 [`sp_CheckCompatibilityCustom`](sql/03_procedures.sql)，精準區分 **`相容`／`部分相容`／`不相容`／`資料不足`／`無適用規則`**（GPU 瓦數與卡長採黃字警示不誤判相符）。 |

---

## 二、專案目錄結構

```text
auction-platform/
├── app/
│   ├── core/
│   │   ├── config.py          # 環境變數與快取 / 併發參數設定 (.env)
│   │   ├── db.py              # SQLAlchemy + pyodbc 連線池、View/SP 參數化查詢、分頁與單往返批次查詢
│   │   ├── errors.py          # AppError 全域例外處理
│   │   ├── security.py        # bcrypt 雜湊、PyJWT 簽發/驗證、RBAC、_jwt_cache / _member_cache
│   │   ├── cache.py           # 執行緒安全 TTLCache + AsyncSingleFlight 防快取擊穿
│   │   ├── bid_gate.py        # 單調價格快速閘道 (AuctionPriceGate) 與事件驅動失敗批次寫入器
│   │   └── shm_gate.py        # 跨 Worker SharedMemory Seqlock 中樞（拍賣狀態、版本號與相容快取共享槽）
│   ├── routers/
│   │   ├── public.py          # /api/public/{method}/{arg}/{id} 三層白名單（含分頁/搜尋與預熱）
│   │   ├── auth.py            # /api/auth/register, /login, /logout, /me
│   │   ├── me.py              # /api/me/listings, /bids, /bid-failures, /deals, /devices
│   │   ├── auctions.py        # 刊登、出價、留言、檢舉、取消、結標、已存與自訂相容性檢查
│   │   ├── deals.py           # 履約完成、棄標登記
│   │   └── admin.py           # 圖片審核、檢舉裁決、留言隱藏、會員停權/升權、暫停/測試品管理與稽核
│   ├── schemas.py             # Pydantic 請求驗證模型
│   └── main.py                # FastAPI 入口、Pure ASGI 安全標頭、HyperEdge 邊緣層與自動結標任務
├── sql/
│   ├── 00_create_database.sql # 建立資料庫、相容性層級 >= 130、開啟 READ_COMMITTED_SNAPSHOT
│   ├── 01_tables.sql          # 19 張正規化資料表、PK/FK/UQ/CK 與 15 條覆蓋/過濾索引
│   ├── 02_views.sql           # 21 個 vd_* 查詢檢視表
│   ├── 03_procedures.sql      # 5 個 fn_* + 29 個預存程序（27 個對外 sp_* + 2 個內部 usp_*）
│   ├── 04_security.sql        # api_role / auction_api 最小權限授權腳本
│   ├── 05_seed.sql            # 分類、規格定義、相容規則、同義詞知識庫、5 組 Demo 帳號與 14 筆拍賣
│   └── CreateAuctionDB.bat    # Windows 本機一鍵建立/重置資料庫批次檔
├── scripts/
│   └── init_db.py             # 跨平台 Python SQL 初始化腳本（供 Docker Compose 與 GitHub Actions CI 使用）
├── perf/                      # Locust / 多程序截標與搶標風暴壓測套件
├── tests/                     # 24 項自動化整合測試（14 項商業規則/併發/相容 + 10 項資安測試）
├── main.py                    # 跨平台啟動入口（支援任意目錄 python main.py --port ...）
├── run.bat / start.bat        # Windows  portable 啟動腳本（自動偵測 venv/.venv/python 呼叫 main.py）
├── .github/workflows/ci.yml   # GitHub Actions CI：啟動 SQL Server 2022 容器初始化並跑全套 pytest
├── Dockerfile                 # python:3.12-slim-bookworm + ODBC Driver 18（非 root appuser、無 --reload）
└── docker-compose.yml         # SQL Server 2022 (預設 11433:1433) + db-init + FastAPI (7777:7777) 一鍵編排
```

---

## 三、快速啟動方式

> 本機 SQL Server 2022 Express 與 ODBC Driver 18 從零安裝步驟請參閱 [`docs/01_環境架設指南.md`](docs/01_環境架設指南.md)。

### 方式 A：Windows 本機執行

1. **建立或重置資料庫（含乾淨 Demo 種子資料，請先切換至專案根目錄）**：
   ```powershell
   cd sql
   .\CreateAuctionDB.bat localhost\SQLEXPRESS AuctionDB 1
   cd ..
   ```
2. **設定 `.env` 並啟動伺服器**：
   由 [`.env.example`](.env.example) 複製建立 `.env`，接著執行 `python main.py` 或 [`run.bat`](run.bat)（會自動尋找 `venv`／`.venv`／系統 `python`，跨機皆可直接執行）：
   ```powershell
   python main.py
   # 或指定自訂埠與熱重載：python main.py --port 8000 --reload
   ```
   - **前端展示網頁**：`http://127.0.0.1:7777`
   - **Swagger OpenAPI 互動文件**：`http://127.0.0.1:7777/api/docs`
   - **健康檢查端點**：`http://127.0.0.1:7777/api/health`
3. **執行自動化測試（24 項規則、併發與資安測試）**：
   ```powershell
   pytest -v -p no:logging
   ```

### 方式 B：Docker Compose 一鍵啟動（已於本機 Docker Engine `29.10.2` / Compose `v5.8.1` 實機驗證通過）

> 註：專案提供完整 [`Dockerfile`](Dockerfile)、[`docker-compose.yml`](docker-compose.yml) 與 [`scripts/init_db.py`](scripts/init_db.py)。宿主機資料庫埠預設映射 `${MSSQL_HOST_PORT:-11433}:1433`，可直接與 Windows 本機 `SQLEXPRESS (1433)` 共存不衝突。

```bash
cp .env.example .env
# 請務必修改 .env 內的 MSSQL_SA_PASSWORD、DB_PASSWORD 與 JWT_SECRET_KEY 為高強度密鑰
docker compose up --build -d
```
- 啟動流程：`db`（SQL Server 2022 Express + `mssql_data` volume 持久化）健康檢查通過 → `db-init` 執行 `scripts/init_db.py --reset 0 --seed 1`（冪等建表並僅於空庫時匯入種子資料，實測重啟後略過 `05_seed.sql` 保留既有資料）→ `api` 啟動 Uvicorn（非 root 帳號 `appuser`、停用 `--reload`、通過 `/api/health` 健康檢查）。

### 方式 C：GitHub Codespaces 雲端一鍵執行（免本機安裝）

本專案內建 [`.devcontainer/`](.devcontainer/devcontainer.json) 設定，可直接於 GitHub 雲端啟動 **FastAPI + SQL Server 2022** 完整執行環境：

1. 開啟 GitHub 儲存庫，點選 **`<> Code` → `Codespaces` → `Create codespace on main`**。
2. 等待容器建置完成後，`.devcontainer/setup.sh` 會自動安裝套件、產生 `.env`（含隨機 `JWT_SECRET_KEY`）、等待 SQL Server 就緒並執行 `scripts/init_db.py`。
3. 於 Codespace 終端機執行：
   ```bash
   python main.py          # 啟動後自動轉發 7777 埠並開啟首頁與 /api/docs
   pytest -v -p no:logging # 執行 24 項真實資料庫整合測試
   ```
4. **手動觸發雲端驗證**：亦可於 GitHub 儲存庫 **`Actions` → `CI (FastAPI + SQL Server pytest)` → `Run workflow`** 手動跑完建庫、冪等檢查、`python main.py` 實機冒煙測試、24 項 `pytest` 及 Docker／DevContainer 映像驗證。

---

## 四、API 路由與資料庫物件對應一覽（33 條 Router 路由 + `/api/health`；各端點審查詳見 [`psql.md`](psql.md#三全部-api-用途與合併冗餘審查)）

### 1. 公開檢視表查詢路由（三層白名單：`method > arg > type checking`）

| HTTP 方法與路徑 | 說明 | 底層 SQL View |
|---|---|---|
| `GET /api/public/category/pcid/{id}` | 依父分類 ID 查詢子分類與進行中拍賣數（`0` 為頂層） | `dbo.vd_category` |
| `GET /api/public/categorytree/rootid/{id}` | 查詢遞迴展開之分類樹與葉節點標記 (`0` 為全樹) | `dbo.vd_categorytree` |
| `GET /api/public/categoryspec/cid/{id}` | 查詢指定分類綁定之必填／選填規格欄位定義 | `dbo.vd_categoryspec` |
| `GET /api/public/auctionlist/cid/{id}` | 查詢分類下拍賣列表（`0` 為全部；支援 `status`、`sort`、`skip`、`limit` (`1..200`)、`search`，分頁／搜尋回傳 `X-Total-Count`） | `dbo.vd_auctionlist` |
| `GET /api/public/auction/aid/{id}` | 查詢單一拍賣詳情（含底價達標狀態、延標次數、遮罩得標者） | `dbo.vd_auction` |
| `GET /api/public/bids/aid/{id}` | 查詢拍賣之公開透明出價歷史紀錄 | `dbo.vd_bidhistory` |
| `GET /api/public/comments/aid/{id}` | 查詢拍賣之全部問與答留言（含管理員軟隱藏標記） | `dbo.vd_comment` |
| `GET /api/public/images/aid/{id}` | 查詢拍賣已通過審核 (`Approved`) 之商品圖片 | `dbo.vd_itemimage` |
| `GET /api/public/specs/aid/{id}` | 查詢拍賣商品之規格鍵值列表 | `dbo.vd_itemspec` |
| `GET /api/public/credit/mid/{id}` | 查詢會員公開信用統計（刊登數、成交數、買入數、棄標數） | `dbo.vd_member_credit` |
| `GET /api/public/compatrules/cid/{id}` | 查詢商品分類適用之相容性規則定義（`0` 為全部） | `dbo.vd_compat_rule` |
| `GET /api/public/synonyms/cid/{id}` | 查詢規格簡稱與多語系同義詞字典（`0` 為全部） | `dbo.vd_spec_synonym` |

### 2. 身份驗證、會員中心、競標、成交與管理後台路由

| 模組 | HTTP 方法與路徑 | 權限要求 | 功能說明 | 底層 SQL View / SP |
|---|---|---|---|---|
| **Health** | `GET /api/health` | 公開 | 檢查 API 與資料庫實際查詢存活狀態 | `dbo.vd_category` |
| **Auth** | `POST /api/auth/register` | 公開 | 註冊新會員（`bcrypt` 雜湊密碼） | `dbo.sp_RegisterMember` |
| **Auth** | `POST /api/auth/login` | 公開 | 登入並簽發 `HttpOnly` JWT Cookie | `dbo.sp_GetMemberForLogin`, `dbo.sp_RecordLogin` |
| **Auth** | `POST /api/auth/logout` | 公開 | 清除 JWT Cookie 登出 | — |
| **Auth** | `GET /api/auth/me` | 登入會員 | 取得目前登入者基本資料與角色 | `dbo.sp_GetMemberByID` |
| **Me** | `GET /api/me/listings` | 登入會員 | 查詢自己刊登的所有拍賣 | `dbo.vd_my_listing` |
| **Me** | `GET /api/me/bids` | 登入會員 | 查詢自己參與競標的拍賣與領先／得標狀態 | `dbo.vd_my_bidding` |
| **Me** | `GET /api/me/bid-failures` | 登入會員 | 查詢被超越或遭大幅跳價搶標失敗的歷史紀錄 | `dbo.vd_my_bid_failure` |
| **Me** | `GET /api/me/deals` | 登入會員 | 查詢自己買賣雙方的得標交易紀錄 | `dbo.vd_my_deal` |
| **Me** | `GET /api/me/devices` | 登入會員 | 查詢個人現有設備與規格摘要 | `dbo.vd_my_device` |
| **Me** | `POST /api/me/devices` | 登入會員 | 新增個人設備（相容性檢查用） | `dbo.sp_CreateDevice` |
| **Me** | `DELETE /api/me/devices/{device_id}` | 登入會員 | 刪除個人設備（校驗擁有權防 BOLA） | `dbo.sp_DeleteDevice` |
| **Auction** | `POST /api/auctions` | 登入會員 | 刊登二手商品拍賣（含原廠連結與必填規格檢核） | `dbo.sp_CreateAuction` |
| **Auction** | `POST /api/auctions/{aid}/bids` | 登入會員 | 出價競標（單調閘道快拒 + `UPDLOCK+HOLDLOCK` + 延標） | `dbo.sp_PlaceBid`, `dbo.sp_RecordBidFailuresBatch` |
| **Auction** | `POST /api/auctions/{aid}/comments` | 登入會員 | 發表拍賣公開留言 | `dbo.sp_AddComment` |
| **Auction** | `POST /api/auctions/{aid}/cancel` | 賣家／管理員 | 取消尚無人出價之拍賣 | `dbo.sp_CancelAuction` |
| **Auction** | `POST /api/auctions/{aid}/close` | 登入會員 | 手動觸發到期拍賣結標判定 | `dbo.sp_CloseAuction` |
| **Auction** | `GET /api/auctions/{aid}/compatibility` | 登入會員 | 已登錄個人設備與商品相容性檢查 | `dbo.sp_CheckCompatibility` / `fn_CheckCompatibility` |
| **Auction** | `POST /api/auctions/{aid}/compatibility/custom` | 公開 / Admin | 自訂文字、規格、同義詞與數值容錯相容性檢查 | `dbo.sp_CheckCompatibilityCustom` |
| **Auction** | `POST /api/auctions/{aid}/reports` | 登入會員 | 檢舉不實商品、無效圖片或棄標申訴 | `dbo.sp_CreateReport` |
| **Deal** | `POST /api/deals/{deal_id}/complete` | 買家／賣家 | 確認線下履約完成交易 | `dbo.sp_CompleteDeal` |
| **Deal** | `POST /api/deals/{deal_id}/abandon` | 買家／賣家 | 登記棄標並寫入原因（計入買家公開棄標次數） | `dbo.sp_AbandonDeal` |
| **Admin** | `GET /api/admin/images/pending` / `POST .../review` | `Admin` | 待審商品圖片清單與核准／退回 | `vd_admin_pending_image`, `sp_ReviewImage` |
| **Admin** | `GET /api/admin/reports` / `POST .../resolve` | `Admin` | 檢舉／棄標申訴列表與裁決 | `vd_admin_report`, `sp_ResolveReport` |
| **Admin** | `POST /api/admin/comments/{comment_id}/hide` | `Admin` | 軟隱藏違規留言（保留總留言數） | `sp_HideComment` |
| **Admin** | `PATCH /api/admin/members/{member_id}` | `Admin` | 合併停權／復權與角色變更（同步失效會員快取） | `sp_SetMemberStatus`, `sp_SetMemberRole` |
| **Admin** | `GET /api/admin/auctions` / `POST .../bidding-pause` | `Admin` | 後台全部拍賣管理、暫停競標與測試品隔離控制 | `vd_admin_auction`, `sp_SetAuctionBiddingPaused` |
| **Admin** | `POST /api/admin/auctions/{aid}/test-timing` / `GET .../deadline-snapshot` / `GET /api/admin/perf/invariants` | `Admin` | 測試品倒數調整、截標快照與 8 項全景帳務不變量稽核 | `sp_SetTestAuctionTiming`, `sp_GetAuctionDeadlineSnapshot`, `sp_VerifyPerfInvariants` |

---

## 五、內建 Demo 測試帳號與壓測里程碑

所有內建帳號密碼皆為 **`Passw0rd!`**（前端右上角下拉選單可一鍵切換）：`alice`（攝影賣家）、`bob`（電腦硬體控）、`carol`（影音工作室）、`dave`（含一筆棄標紀錄）、`admin`（平台管理員）。

- **自動化 CI**：[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 於每次 `push`、`pull_request` 或手動 `workflow_dispatch` 自動啟動官方 SQL Server 2022 容器，執行建庫、冪等重跑、`python main.py` 實機冒煙測試、24 項 `pytest` 與 Docker／Codespaces 映像驗證。
- **延伸課程文件**：[`psql.md`](psql.md)（W01–W12 驗收對照與全 API 審查）、[`ai.md`](ai.md)（AI 協作決策與實測抓錯 8 大案例）。
- **高效能壓測成果（[docs/perf_log.md](docs/perf_log.md)）**：由 Baseline（`89.68 req/s`, P50 `6,900 ms`）歷經多輪調優至 Round 4（`perf-r4`），在同機達到 Locust **5,000 VUs / `600` 在途連線 `2,623.75 req/s`（尖峰 `3,166.80 req/s`）**，以及 16,000 筆熱門搶標風暴 **`5,146.88 bids/s`（P50 `62.39 ms`、`15,998/15,998` 失敗 1:1 持久化、8 項 DB 不變量為 `0`）**。
