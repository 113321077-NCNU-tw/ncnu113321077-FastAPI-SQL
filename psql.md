>[!TIP]
> **Github**：[**ncnu113321077-FastAPI-SQL**](https://github.com/113321077-NCNU-tw/ncnu113321077-FastAPI-SQL)
# 專案架構、W01–W12 課程驗收與 API 審查對照（`psql.md`）

- **學號／姓名**：`113321077 陳溢謙`
- **技術定位**：本專案資料庫採用 **Microsoft SQL Server 2022 Express（非 PostgreSQL）**；完整實作為 **FastAPI + SQL Server 2022 Express（`19` 表 / `15` 索引 / `21` 個 `vd_*` Views / `29` 個 SP / `5` 個 `fn_*` / `api_role` 零表權限）**，同時實機完成 **Docker Compose 容器化驗證**。
- **延伸文件**：[`README.md`](README.md)（快速啟動與帳號導覽）、[`ai.md`](ai.md)（AI 決策、實測抓錯 8 大案例與 00 簡報 16 題完整答辯）、[`docs/perf_log.md`](docs/perf_log.md)（4 輪壓測與截標併發紀錄）。

---

## 一、專案架構與目錄總覽

### 1.1 完整目錄樹

```text
auction-platform/
├── main.py                           # 跨平台啟動入口（動態解析根目錄與 .env，任意目錄 `python main.py --port ...` 皆可執行）
├── app/                              # FastAPI 後端應用
│   ├── main.py                       # 應用核心：FastAPI 註冊、CORS（含 PATCH）、SecurityHeaders & HyperEdge 中介層、靜態 web/ 掛載、自動結標排程
│   ├── schemas.py                    # Pydantic v2 請求白名單驗證模型（16 個 Input Schema，錯誤統一回 HTTP 422）
│   ├── core/                         # 共用基礎設施層（DB / Auth / 快取 / 高併發控制）
│   │   ├── config.py                 # 讀取 .env 設定與啟動期必要密鑰檢查（DB_*、JWT_SECRET_KEY、AUTH_COOKIE_SECURE）
│   │   ├── db.py                     # SQLAlchemy+pyodbc 連線池、query_view()、call_sp()、分頁 query_auctionlist_page() 與單往返批次查詢
│   │   ├── errors.py                 # 統一商業例外 AppError（對應 SP THROW 50xxx）
│   │   ├── security.py               # bcrypt 雜湊（防計時攻擊）、HS256 JWT Cookie/Bearer 驗證、RBAC、LoginThrottle、會員快取失效
│   │   ├── cache.py                  # 執行緒安全 bounded TTLCache + AsyncSingleFlight（防快取擊穿）
│   │   ├── bid_gate.py               # 單調價格快速閘道 (AuctionPriceGate) 與事件驅動失標批次寫入 (GroupCommitFailureBatcher)
│   │   └── shm_gate.py               # 跨 Worker SharedMemory Seqlock 狀態中樞（拍賣門檻、快取版本號與相容結果共享槽）
│   └── routers/                      # 依「權限邊界」拆分的 6 個路由模組
│       ├── public.py                 # GET /api/public/{method}/{arg}/{id} 三層白名單（12 個公開 vd_* 查詢＋分頁搜尋）
│       ├── auth.py                   # /api/auth/*（註冊、登入發 HttpOnly Cookie、登出、目前登入者）
│       ├── me.py                     # /api/me/*（JWT 綁定個人刊登、出價、失標紀錄、成交單、個人設備 CRUD）
│       ├── auctions.py               # /api/auctions/*（刊登、出價、留言、取消、結標、已存／自訂相容性檢查、檢舉）
│       ├── deals.py                  # /api/deals/*（確認交易完成、棄標登記）
│       └── admin.py                  # /api/admin/*（待審圖、檢舉裁決、軟隱藏留言、PATCH 會員狀態/角色、測試品隔離與帳務稽核）
├── sql/                              # SQL-First 版控資料庫腳本（冪等可重複執行）
│   ├── 00_create_database.sql        # 建庫（相容性 >= 130）並開啟 READ_COMMITTED_SNAPSHOT（MVCC 讀寫不互鎖）
│   ├── 01_tables.sql                 # 19 張正規化表（PK/FK/UQ/CK）與 15 條覆蓋／過濾索引
│   ├── 02_views.sql                  # 21 個 vd_* 檢視表（欄位遮罩、遞迴分類樹 CTE、反正規化清單與後台視圖）
│   ├── 03_procedures.sql             # 5 個純量/TVF 函式 + 29 個預存程序（27 個對外 sp_* + 2 個內部 usp_*）
│   ├── 04_security.sql               # 建立 api_role / auction_api：零資料表權限，僅 GRANT SELECT vd_* 與 EXECUTE sp_*
│   ├── 05_seed.sql                   # 分類樹、規格欄位、相容規則、同義詞、5 組 Demo 帳號與 14 筆拍賣（含 IsTest 測試品）
│   └── CreateAuctionDB.bat           # Windows 本機一鍵建庫／重置腳本（sqlcmd）
├── scripts/
│   └── init_db.py                    # 跨平台 Python 建庫初始化腳本（--reset 0 保留既有資料，供 Docker 與 CI 使用）
├── web/                              # 原生前端 Demo SPA（由 FastAPI StaticFiles 掛載於 /）
│   ├── index.html                    # 主畫面（含 ?v=6 靜態資源防快取參數）
│   ├── app.js                        # 全站互動與 API 串接腳本
│   └── style.css                     # 介面樣式
├── tests/                            # Pytest 自動化整合測試（100% 直連真實 SQL Server，共 24 項）
│   ├── conftest.py                   # 測試帳號準備、自動隔離與管理員切換夾具
│   ├── test_auction_rules.py         # 14 項：30 執行緒搶標、防狙擊延標、跳價失標、相容引擎、分頁搜尋、分類樹計數
│   └── test_security.py              # 10 項：SQLi、三層白名單、無漏欄位、JWT 竄改、BOLA/RBAC、測試品隔離、合併後 PATCH 權限
├── perf/                             # Locust 壓測與截標併發測試套件（對獨立庫 AuctionDB_Perf 執行）
│   ├── run_benchmark.py / locustfile.py / test_deadline_concurrency.py / seed_perf_db.py / verify_invariants.py / tcp_lb.py
│   └── results/                      # baseline ~ Round 4 (v7_r4_max_host) 實測原始數據
├── docs/
│   ├── 01_環境架設指南.md             # SQL Server Express 2022 + ODBC 18 本機安裝步驟
│   └── perf_log.md                   # 四輪效能調優、STATISTICS 與截標壓測日誌
├── .github/workflows/ci.yml          # GitHub Actions：起 SQL Server 2022 容器初始化並跑完 24 項 pytest
├── Dockerfile                        # python:3.12-slim-bookworm + msodbcsql18（非 root appuser、無 --reload）
├── docker-compose.yml                # db (MSSQL 2022, 11433:1433) → db-init (init_db.py) → api (7777:7777)
├── .dockerignore / .gitignore / .env.example / requirements.txt / pytest.ini
├── run.bat / start.bat               # Windows portable 啟動腳本（無寫死路徑，自動偵測 venv/.venv/python 執行 main.py）
├── psql.md                           # 本文件
└── ai.md                             # AI 協作與 16 題口試問答紀錄
```

### 1.2 主要目錄（必要檔案）

```text
auction-platform/                     # 移機／測試平台純啟動服務之最小必要架構
├── main.py                           # 跨目錄啟動入口
├── run.bat                           # Windows 啟動批次檔（自動偵測直譯器呼叫 main.py）
├── requirements.txt                  # Python 套件相依清單
├── .env                              # 執行期環境設定（依 .env.example 複製）
├── .env.example                      # 環境設定範本
├── Dockerfile                        # 容器部署映像定義（Docker 選用）
├── docker-compose.yml                # 容器編排（Docker 選用）
├── .dockerignore                     # 容器建置忽略清單（Docker 選用）
├── app/                              # FastAPI 後端應用核心
│   ├── __init__.py
│   ├── main.py
│   ├── schemas.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── db.py
│   │   ├── errors.py
│   │   ├── security.py
│   │   ├── cache.py
│   │   ├── bid_gate.py
│   │   └── shm_gate.py
│   └── routers/
│       ├── __init__.py
│       ├── public.py
│       ├── auth.py
│       ├── me.py
│       ├── auctions.py
│       ├── deals.py
│       └── admin.py
├── sql/                              # SQL Server 建庫／檢視表／預存程序／權限／種子腳本
│   ├── 00_create_database.sql
│   ├── 01_tables.sql
│   ├── 02_views.sql
│   ├── 03_procedures.sql
│   ├── 04_security.sql
│   ├── 05_seed.sql
│   └── CreateAuctionDB.bat
├── scripts/                          # 跨平台與容器建庫初始化工具
│   └── init_db.py
└── web/                              # 前端靜態頁面（掛載於 /）
    ├── index.html
    ├── app.js
    └── style.css
```

<details>
<summary>各必要目錄與檔案詳細移機說明（含非運行項目區分）</summary>

| 目錄／位置 | 必要檔案清單 | 移機啟動說明 |
| :--- | :--- | :--- |
| **根目錄啟動與環境** | [`main.py`](main.py)、[`run.bat`](run.bat)、[`requirements.txt`](requirements.txt)、`.env`（由 [`.env.example`](.env.example) 複製設定） | 任意工作目錄執行 `python main.py` 或 Windows 執行 `run.bat` 即可啟動（支援 `--port` / `--host`）；`.env` 存放 DB 連線與 `JWT_SECRET_KEY`。 |
| **`app/`（後端應用核心）** | [`app/main.py`](app/main.py)、[`app/schemas.py`](app/schemas.py)、`app/core/`（`config.py`、`db.py`、`errors.py`、`security.py`、`cache.py`、`bid_gate.py`、`shm_gate.py`）、`app/routers/`（`public.py`、`auth.py`、`me.py`、`auctions.py`、`deals.py`、`admin.py`） | 提供全部 REST API（`/api/*`）、ASGI 安全標頭、高速快取閘道與靜態網站掛載，缺少任一模組即無法啟動。 |
| **`sql/` 與 `scripts/`（資料庫初始化）** | `sql/00_create_database.sql`～`05_seed.sql`、[`sql/CreateAuctionDB.bat`](sql/CreateAuctionDB.bat)（Windows）／[`scripts/init_db.py`](scripts/init_db.py)（跨平台與容器） | 首次於目標主機建置 `19` 張表、`21` 個 Views、`29` 個 SP、`5` 個 `fn_*`、`api_role` 權限與起始資料時必備。 |
| **`web/`（前端頁面）** | [`web/index.html`](web/index.html)、[`web/app.js`](web/app.js)、[`web/style.css`](web/style.css) | 由 `app/main.py` 掛載於 `/`，缺目錄會導致伺服器啟動時 `StaticFiles` 報錯。 |
| **Docker 部署（容器環境選用）** | [`Dockerfile`](Dockerfile)、[`docker-compose.yml`](docker-compose.yml)、[`.dockerignore`](.dockerignore) | 若目標主機採容器化部署（不需手動裝 Python／SQL Server），使用 `docker compose up --build -d` 必備。 |

> **非運行必要項目**：[`tests/`](tests/conftest.py) 與 `pytest.ini` 僅於執行自動化測試時需要；`perf/`、`docs/`、`.github/` 與各 `*.md` 文件屬壓測、CI 與課程報告用途，純啟服環境可省略。

</details>

### 1.3 請求分層與權限隔離架構

```text
HTTP Request (Web UI / Swagger / API Client)
  │
  ├─► SecurityHeaders & HyperEdge ASGI Middleware (app/main.py)
  │     ├─ 注入安全標頭 (nosniff / DENY / no-store / X-Server-Time) & 計時 Log
  │     └─ 邊緣快取直出（未登入 GET /public/*、compat/custom）或單調閘道秒拒低價出價
  │
  ├─► Routers (app/routers/*.py)          ← 依權限切分，無直接 SQL 字串拼接
  ├─► Schemas (app/schemas.py)            ← Pydantic 型別、長度、正則白名單驗證 (422)
  ├─► Core (db.py / security.py / cache)  ← 參數化查詢、JWT+Active 狀態查驗、SingleFlight
  │
  └─► SQL Server 2022 (api_role / auction_api：零資料表讀寫權限)
        ├─ READ  → dbo.vd_* (21 Views，欄位遮罩、遞迴分類、覆蓋索引)
        └─ WRITE → dbo.sp_* (27 對外 SP + 2 內部 usp_*，UPDLOCK+HOLDLOCK 交易 / XACT_ABORT)
```

---

<a id="w-overview"></a>

## 二、W01–W12 課程驗收檢核對照

| 週次 | 課程主題（點選跳轉每週實作） | 本專案實際對應做法與驗收佐證 | 狀態 |
| :--- | :--- | :--- | :---: |
| **W01** | [FastAPI 專案架構與基礎 API](#w01) | [`main.py`](app/main.py) 暴露 `/api/health` 與 `/api/docs`（Swagger）；[`schemas.py`](app/schemas.py) 錯誤型別統一回 `422`；[`requirements.txt`](requirements.txt) 鎖定依賴；[`.gitignore`](.gitignore) 排除 `venv/`、`.env`、`*.log` 並以 `!.env.example` 保留範本檔。 | ✅ |
| **W02** | [資料庫安裝與連線](#w02) | 採 SQL Server 2022 Express + `ODBC Driver 18`（非課綱範例之 PostgreSQL，同採獨立低權限帳號原則）；[`04_security.sql`](sql/04_security.sql) 建 `auction_api`（`api_role`）；[`db.py`](app/core/db.py) 由 `.env` 注入連線資訊，不將密鑰寫入版控或程式碼。 | ✅ |
| **W03** | [Run FastAPI as Web App and API](#w03) | [`main.py`](main.py) 與 [`run.bat`](run.bat) 預設 `--host 0.0.0.0 --port 7777` 供區網 IP 存取；[`app/main.py`](app/main.py) 先註冊 `/api/*` 路由，最後才將 [`web/`](web/index.html) 掛載於 `/`（避免靜態路由攔截 API）。針對 **Browser HTTP Cache**：API 層由中介層統一送出 `Cache-Control: no-store, max-age=0`，靜態前端於 [`index.html`](web/index.html) 帶入 `?v=6` 版本查詢字串（開發除錯亦可搭配無痕或 DevTools `Disable cache`）。 | ✅ |
| **W04** | [CRUD API 完整實作](#w04) | 完整落實 `routers → schemas → core/db → SQL View/SP` 分層：包含個人設備 CRUD（`GET/POST/DELETE /api/me/devices`）、拍賣新增／取消／結標、出價與留言。查無資料或非 Admin 存取 `IsTest=1` 回 **`404`**，業務衝突（低價／自己標／暫停）回 **`409`**，驗證失敗回 **`422`**。 | ✅ |
| **W05** | [關聯式設計：View（解 N+1 與最小權限）](#w05) | 承襲 `TravelTest` 樹狀結構演進為 `19` 張表（`Category` 自參照 + 1:N 拍賣/出價/留言/圖片 + M:N `ItemSpec`/`CategorySpec`/`CompatibilityRule`）。建立 **21 個 `vd_*` View** 搭配覆蓋索引（`IX_ItemImage_Approved_Cover`）及同交易反正規化計數，加上 `query_public_child` 單次往返多結果集，徹底消除 ORM lazy-load 的 **N+1 問題**（以 T-SQL View 一次完成 JOIN，取代 ORM 迴圈查詢）。 | ✅ |
| **W06** | [身份驗證（JWT / OAuth2 & RBAC/BOLA）](#w06) | 註冊採 `bcrypt` 加鹽雜湊；登入簽發 `HS256` JWT 寫入 **`HttpOnly; SameSite=Lax`** Cookie（防 XSS 竊取 `localStorage`，並供 API 工具用 `Bearer` Header）。透過 `get_current_member` 雙查 JWT + DB `Active` 狀態、`/api/me/*` 只信任 JWT `MemberID`（防 BOLA）、`require_admin` 與 SQL `@IsAdmin` 防 BFLA（[`test_security.py`](tests/test_security.py) 10 項全過；未來若需擴充第三方登入可在此路由直接掛接 OAuth2 / OIDC Callback）。 | ✅ |
| **W07** | [EER Model and AI Gen Data](#w07) | 依 4 大業務域正規化建構 19 表 EER 模型；設計兩階段 AI 輔助測資：[`sql/05_seed.sql`](sql/05_seed.sql) 建置 18 個實質分類（不含根節點 `0`）、規格同義詞、規則、5 組帳號與 14 筆展示拍賣；[`perf/seed_perf_db.py`](perf/seed_perf_db.py) 另於隔離庫 `AuctionDB_Perf` 產生 1,219 拍賣 / 9,274 出價壓測資料，完全不污染展示庫。 | ✅ |
| **W08** | [Schema and Reuse Data Views](#w08) | 利用 `dbo` 內部資料表與 **`api_role`（零直接表權限，僅讀 `vd_*` / 執行 `sp_*`）** 建立資料安全邊界；並設計泛型端點 `GET /api/public/{method}/{arg}/{id}` 透過 `method > arg > integer id` 三層白名單與共用 `query_view()` **重複利用 12 個公開 `vd_*` Views**（對照課程共用 `eer_subclass` 重用查詢視圖概念）。 | ✅ |
| **W09** | [進階查詢：分頁、篩選、搜尋](#w09) | `GET /api/public/auctionlist/cid/{id}` 支援組合 `status`、`sort`（白名單字典防注入）、`search`（`ESCAPE '\'` 跳脫 `_`/`%`/`[` 參數化 `LIKE`）、`skip` 與 `limit(1..200)`；[`query_auctionlist_page`](app/core/db.py) 以 `COUNT(*) OVER()` + `OFFSET ... FETCH NEXT` 回傳 `X-Total-Count`，超限如 `limit=201` 回 `422`（大數據量建議演進為 Keyset Cursor + SQL Server Full-Text Index）。 | ✅ |
| **W10** | [錯誤處理、Logging、Middleware](#w10) | 商業規則錯誤（`AppError` / SP `THROW 50xxx`）統一回傳結構化 JSON（搶標失敗 `409` 含 `OUTBID_RAPID_JUMP` 與 `latest_auction`）；系統 500 僅伺服端 `log.exception` 不洩露 SQL；`SecurityHeadersASGIMiddleware` 追蹤請求耗時與安全標頭，`AuditLog`／`BidFailureLog` 記錄軌跡且**絕不寫入密碼或 Token**；高併發失標記錄採 `GroupCommitFailureBatcher` 事件批次寫入（對照 `BackgroundTasks` 與 Message Queue）。 | ✅ |
| **W11** | [Docker 化（已於本機實機驗證通過）](#w11) | Docker Engine `29.10.2` / Compose `v5.8.1` 實機驗證成功：[`Dockerfile`](Dockerfile) 鎖定 `python:3.12-slim-bookworm` + `msodbcsql18`、非 root `appuser` 且不開 `--reload`；[`docker-compose.yml`](docker-compose.yml) 將容器 DB `1433` 映射宿主 `${MSSQL_HOST_PORT:-11433}`（避開本機 `SQLEXPRESS`）、密鑰皆由環境變數注入不寫死；實測 `db` healthy → [`scripts/init_db.py`](scripts/init_db.py) 依序執行 `00`～`05` 冪等建庫 → `api` healthy → `GET /api/health` / Web UI / 分頁 / `HttpOnly` 登入全通，重啟再跑 `db-init` 確實略過種子保留既有資料。 | ✅ |
| **W12** | [部署與整合專題](#w12) | 補齊 [`README.md`](README.md)、[`.github/workflows/ci.yml`](.github/workflows/ci.yml)（CI 起官方 MSSQL 容器跑完 24 項測試）與資安上線檢核清單（正式 HTTPS 環境必設 `AUTH_COOKIE_SECURE=true`、`DEBUG=false`、前置反向代理 TLS + Rate Limit + 收斂 CORS）。本機 `pytest -v -p no:logging` 維持 **24/24 全數通過**。 | ✅ |

---

## 三、全部 API 用途與狀態定位

> 本專案在 FastAPI 共註冊 **34 條路由定義**（`app/main.py` 1 條 `/api/health` + `6` 個 Router 共 `33` 條路由），其中公開泛型路由 `/api/public/{method}/{arg}/{id}` 內部透過 `METHODS` 白名單對應 **12 種公開查詢端點**（展開合計 **45 項 API 能力**）。

### 3.1 全端點清冊與使用與盤點

| 模組 | 方法與路徑 | 用途與底層 DB 物件 | 呼叫來源 (`UI` / `pytest` / `perf`) | 結論 |
| :--- | :--- | :--- | :--- | :--- |
| **System** | `GET /api/health` | 查 `vd_category` 驗證 DB 存活 (`{"status":"ok"}`) | Docker healthcheck、`pytest`、`perf` | **保留（必備）** |
| **Public** | `GET /api/public/category/pcid/{id}` | 依父分類查子分類 (`vd_category`) | 資安測試 | **前端已移除重複呼叫**（`web/app.js` 改由 `categorytree` 直取）；後端保留供單層懶載入 |
| **Public** | `GET /api/public/categorytree/rootid/{id}` | 查全部分類樹、階層路徑與 `ActiveCount` (`vd_categorytree`) | `web/app.js` L131、`pytest`、`locust`、`run_benchmark` | **保留（核心）** |
| **Public** | `GET /api/public/categoryspec/cid/{id}` | 查分類必填／選填規格欄位 (`vd_categoryspec`) | `web/app.js` L170（刊登與建設備表單） | **保留** |
| **Public** | `GET /api/public/auctionlist/cid/{id}` | 分類拍賣清單 + 狀態/排序/分頁/搜尋 (`vd_auctionlist`) | `web/app.js` L191、`pytest`、`locust`、`verify` | **保留（核心）** |
| **Public** | `GET /api/public/auction/aid/{id}` | 單場拍賣詳情與底價達標狀態 (`vd_auction`) | `web/app.js` L260、`pytest`、`locust` | **保留（核心）** |
| **Public** | `GET /api/public/bids/aid/{id}` | 公開出價紀錄、遮罩帳號與毫秒時間 (`vd_bidhistory`) | `web/app.js` L261、`pytest`、`locust` | **保留**（獨立短快取） |
| **Public** | `GET /api/public/comments/aid/{id}` | 公開問答與軟隱藏標記 (`vd_comment`) | `web/app.js` L262、`pytest`、`locust` | **保留** |
| **Public** | `GET /api/public/images/aid/{id}` | 已核准公開圖片 (`vd_itemimage`) | `web/app.js` L264、`pytest`、`locust` | **保留**（300s 靜態快取） |
| **Public** | `GET /api/public/specs/aid/{id}` | 商品規格鍵值 (`vd_itemspec`) | `web/app.js` L263、`pytest`、`locust` | **保留**（300s 靜態快取） |
| **Public** | `GET /api/public/credit/mid/{id}` | 賣家／會員公開信用與棄標次數 (`vd_member_credit`) | `web/app.js` L267 | **保留** |
| **Public** | `GET /api/public/compatrules/cid/{id}` | 該分類適用相容規則清單 (`vd_compat_rule`) | `web/app.js` L268、`locust` | **保留**（300s 靜態快取） |
| **Public** | `GET /api/public/synonyms/cid/{id}` | 多語系與縮寫同義詞字典 (`vd_spec_synonym`) | `pytest`（測試同義詞引擎）、`locust` | **保留（UI 未接線，可供前端自動提示用）** |
| **Auth** | `POST /api/auth/register` | 新會員註冊 (`bcrypt` + `sp_RegisterMember`) | `conftest.py`（測試動態建帳號） | **保留（UI 未做註冊表單，改採 Demo 快速切換）** |
| **Auth** | `POST /api/auth/login` | 帳密登入、防爆破限流、簽發 `HttpOnly` JWT Cookie + JSON Token | `web/app.js` L85、`pytest`、`locust` | **保留（必備）** |
| **Auth** | `POST /api/auth/logout` | 清除 `access_token` Cookie 登出 | `web/app.js` L103 | **保留（必備）** |
| **Auth** | `GET /api/auth/me` | 取得目前登入者基本資料與角色 (`sp_GetMemberByID`) | `web/app.js` L64、`pytest`、`locust` | **保留（必備）** |
| **Me** | `GET /api/me/listings` | 我刊登的拍賣 (`vd_my_listing`) | `web/app.js` L705、`pytest`、`locust` | **保留** |
| **Me** | `GET /api/me/bids` | 我參與出價的拍賣領先狀態 (`vd_my_bidding`) | `web/app.js` L704、`locust` | **保留** |
| **Me** | `GET /api/me/bid-failures` | 我的失標與跳價超越紀錄 (`vd_my_bid_failure`，可篩 `?aid=`) | `pytest`（驗證 409 後可追溯紀錄） | **保留（UI 未獨立頁籤，改於 409 回應即時彈出）** |
| **Me** | `GET /api/me/deals` | 我身兼買/賣方的成交單 (`vd_my_deal`) | `web/app.js` L706 | **保留** |
| **Me** | `GET /api/me/devices` | 我儲存的相容比較設備清單 (`vd_my_device`) | `web/app.js` L69/703 | **保留** |
| **Me** | `POST /api/me/devices` | 新增個人設備 (`sp_CreateDevice`) | `web/app.js` L816、`pytest` | **保留** |
| **Me** | `DELETE /api/me/devices/{device_id}` | 刪除個人設備並查擁有權 (`sp_DeleteDevice`) | `web/app.js` L725、`pytest`（BOLA 測試） | **保留** |
| **Auctions** | `POST /api/auctions` | 刊登二手商品與必填規格檢核 (`sp_CreateAuction`) | `web/app.js` L681、`pytest` | **保留** |
| **Auctions** | `POST /api/auctions/{aid}/bids` | 出價（單調閘道秒拒＋`UPDLOCK`＋延標＋失標批次） | `web/app.js` L488、`pytest`、`locust` | **保留（核心）** |
| **Auctions** | `POST /api/auctions/{aid}/comments` | 發表問答留言 (`sp_AddComment`) | `web/app.js` L550、`pytest`、`locust` | **保留** |
| **Auctions** | `POST /api/auctions/{aid}/cancel` | 賣家於無出價前取消拍賣 (`sp_CancelAuction`) | `pytest` | **保留（UI 尚未接取消按鈕）** |
| **Auctions** | `POST /api/auctions/{aid}/close` | 手動觸發到期拍賣結標 (`sp_CloseAuction`) | `pytest`、`perf` 截標測試 | **可評估限縮權限**：常態已有背景排程自動結標，主要供測試或賣家即時結標用 |
| **Auctions** | `GET /api/auctions/{aid}/compatibility` | 用「已存個人設備 ID」檢查相容性 (`sp_CheckCompatibility`) | `web/app.js` L631、`pytest`（含 BOLA） | **刻意分離（不建議合併，見 3.2 #4）** |
| **Auctions** | `POST /api/auctions/{aid}/compatibility/custom` | 免登入自訂文字/同義詞/容錯相容檢查 (`sp_CheckCompatibilityCustom`) | `web/app.js` L598、`pytest`、`locust` | **刻意分離（不建議合併，見 3.2 #4）** |
| **Auctions** | `POST /api/auctions/{aid}/reports` | 會員檢舉不實商品、圖片或棄標申訴 (`sp_CreateReport`) | `web/app.js` L640 | **保留** |
| **Deals** | `POST /api/deals/{deal_id}/complete` | 賣家確認線下履約完成 (`sp_CompleteDeal`) | `web/app.js` L793 | **可選合併**（見 3.2 #2） |
| **Deals** | `POST /api/deals/{deal_id}/abandon` | 買/賣家登記棄標與原因 (`sp_AbandonDeal`) | `web/app.js` L802 | **可選合併**（見 3.2 #2） |
| **Admin** | `GET /api/admin/images/pending` | 查詢待審圖片 (`vd_admin_pending_image`) | `web/app.js` L832 | **保留** |
| **Admin** | `POST /api/admin/images/{image_id}/review` | 核准或退回圖片並清快取 (`sp_ReviewImage`) | `web/app.js` L856/863 | **保留** |
| **Admin** | `GET /api/admin/reports` | 檢舉與申訴清單 (`vd_admin_report`) | `web/app.js` L833、`pytest` | **保留** |
| **Admin** | `POST /api/admin/reports/{report_id}/resolve` | 裁決檢舉（可連動棄標標記）(`sp_ResolveReport`) | `web/app.js` L901/911 | **保留** |
| **Admin** | `POST /api/admin/comments/{comment_id}/hide` | 軟隱藏違規留言且維持總數 (`sp_HideComment`) | —（僅 Swagger／後端就緒，UI 與 `pytest` 尚未呼叫） | **保留（UI／測試未接線，可供 Swagger／管理用）** |
| **Admin** | `PATCH /api/admin/members/{member_id}` | 會員停權／復權及／或角色變更（`Admin`/`Member`）並清快取 (`sp_SetMemberStatus` / `sp_SetMemberRole`) | `conftest.py` L55、`pytest` | **已合併**（原 `/status` 與 `/role` 二合一，僅傳空 body 回 `422`） |
| **Admin** | `GET /api/admin/auctions` | 管理全部拍賣含 `IsTest` 與暫停狀態 (`vd_admin_auction`) | `web/app.js` L834、`pytest`、`locust` | **保留** |
| **Admin** | `POST /api/admin/auctions/{aid}/bidding-pause` | 切換拍賣暫停競標或 `IsTest` 隔離 (`sp_SetAuctionBiddingPaused`) | `web/app.js` L534/947/962、`pytest` | **保留** |
| **Admin** | `POST /api/admin/auctions/{aid}/test-timing` | 調整測試品剩餘毫秒（僅供測試／壓測） | `pytest`、`perf` | **正式版應加環境開關停用** |
| **Admin** | `GET /api/admin/auctions/{aid}/deadline-snapshot` | 讀取單場結標與出價一致性快照 | `pytest`、`perf` | **正式版應加環境開關停用** |
| **Admin** | `GET /api/admin/perf/invariants` | 檢查全庫 8 項帳務與欄位一致性不變量 | —（`perf/verify_invariants.py` 實際直呼 SP，此 HTTP 端點為手動稽核包裝） | **正式版可移除或加開關**（屬壓測手動稽核包裝） |

### 3.2 合併、冗餘與架構取捨總結

1. **已實作合併（Member 管理：`PATCH /api/admin/members/{member_id}`）**：
   - 已將原本兩支 `POST /api/admin/members/{member_id}/status` 與 `POST /api/admin/members/{member_id}/role` 整併為單一 **`PATCH /api/admin/members/{member_id}`**（支援同時或分別傳入 `status` / `role_id`，全空則回 `422`），更新後統一清除 `invalidate_member_cache(member_id)`，管理路由精簡 1 支且通過 `test_admin_patch_member_merged_endpoint` 驗證（`CORSMiddleware` 亦已補上 `"PATCH"`）。
2. **可選合併但保留更清晰（Deal 狀態異動：`complete` vs `abandon`）**：
   - `POST /api/deals/{deal_id}/complete` 與 `POST /api/deals/{deal_id}/abandon` 理論上可合併為 `PATCH /api/deals/{deal_id}`（以 `action` 區分）。但因「履約完成」僅限賣家且不需理由，而「棄標」可由買賣雙方觸發並**強制填寫 `reason`**，維持獨立動作端點能讓 Pydantic Schema 驗證直接寫死必填欄位、Swagger 文件與審計語意更明確。
3. **已消除前端重複呼叫（`web/app.js` `categorytree` 取代 `category/pcid/0`）**：
   - 已於 [`vd_categorytree`](sql/02_views.sql) 補上各節點 `ActiveCount` 並在 [`invalidate_auctionlist_cache`](app/routers/public.py#L46-L48) 連動失效分類靜態快取；[`web/app.js`](web/app.js#L130-L148) 載入左側目錄樹時改為**只請求 `GET /api/public/categorytree/rootid/0`** 一次取回頂層、子層、葉節點與計數（省下原先對 `/category/pcid/0` 的重複請求，後端該端點則保留給單層懶載入與 `/api/health` 使用）。
4. **刻意分離、不建議合併的設計（3 處）**：
   - **相容性檢查 2 支（`GET /compatibility` vs `POST /compatibility/custom`）**：前者需登入並驗 `device_id` 擁有權（BOLA），適合 `GET` 查詢參數；後者允許**匿名試算**、接收複雜 JSON（`free_text` + `specs[]` + 容錯百分比），用 `POST` 可防止長字串被反向代理 Access Log 記錄，且能被 `HyperEdge` + `SharedGateHub` 做內容定址高速快取。
   - **出價狀態 vs 失標流水（`GET /me/bids` vs `GET /me/bid-failures`）**：前者看「參與過的每一場拍賣目前是否領先/得標」，後者是「每次搶標失敗毫秒紀錄」且支援 `?aid=` 過濾；兩者粒度與分頁需求不同，不應混成單一大型 JSON。
   - **商品詳情頁多支 `GET /api/public/*`（`auction` / `specs` / `images` / `bids` / `comments` / `credit` / `compatrules`）**：表面看一次點開商品會發 7 支請求，但這切合**快取生命週期分離**——`specs`、`images`、`compatrules` 為 300s 靜態／長快取，`bids` 與 `auction` 則會在每次出價時立即精準失效（`bid_ver`）；若硬合併為一支 `/full-detail`，每次有人出價都會連帶把不會變動的圖片/規格/規則快取全部打穿。若日後考量極限弱網手機體驗，正確作法是保留現有細粒度快取端點並額外提供一支選用 BFF 聚合端點。
5. **僅供測試／壓測使用之管理端點（建議正式版移除或關閉開關）**：
   - `POST /api/admin/auctions/{aid}/test-timing`、`GET /api/admin/auctions/{aid}/deadline-snapshot` 專供 `pytest` 與 `perf/` 截標測試使用；而 `GET /api/admin/perf/invariants` 連 [`perf/verify_invariants.py`](perf/verify_invariants.py) 實際上也是直接呼叫 `sp_VerifyPerfInvariants` 而非透過 HTTP，屬於純壓測手動稽核包裝端點——三者於正式公開部署時應直接移除或透過環境變數（如 `ENABLE_TEST_ENDPOINTS=false`）在啟動期略過掛載，減少管理後台暴露面；`POST /api/auctions/{aid}/close` 在生產環境有背景 `sp_CloseExpiredAuctions` 接管下，亦可限縮為僅限賣家或 Admin 手動觸發。
6. **後端已實作就緒、但目前 Web UI（或部分自動化測試）尚未接線之端點**：
   - `POST /api/auth/register`、`GET /api/me/bid-failures`、`POST /api/auctions/{aid}/cancel`、`GET /api/public/synonyms/cid/{id}`、`PATCH /api/admin/members/{member_id}` 皆已完成後端實作並有 `pytest` 覆蓋（其中 `PATCH /members/{id}` 亦於測試驗證停權與升降權）；而 `POST /api/admin/comments/{comment_id}/hide` 則已完成後端 Router 與 SQL 預存程序實作、可透過 Swagger `/api/docs` 呼叫，僅尚未接入 Web Demo UI（以及 `pytest` 主測試路徑）。

---

## 四、實機驗證數據摘要

### 4.1 W11 Docker Compose 實機驗證紀錄（本機實測）

- **環境版本**：Docker Engine `29.10.2`、Docker Compose `v5.8.1`（Linux `x86_64` 容器）
- **實機執行步驟與通過項目**：
  1. `docker compose --env-file ... config --quiet` → 驗證編排語法通過（Exit 0）。
  2. `docker compose --env-file ... up --build -d` → `mcr.microsoft.com/mssql/server:2022-latest` 與 `python:3.12-slim-bookworm` + `msodbcsql18` 編譯與啟動完成；`db` (`11433:1433`, `healthy`) → `db-init`（依序執行 `00`～`05`，其中 `01`～`05` 共 102 批次，輸出 `資料庫 AuctionDB 初始化成功！`，`Exited (0)`）→ `api` (`7777:7777`, `healthy`)。
  3. **容器 HTTP Smoke Test**：
     - `GET /api/health` → `200 {"status":"ok"}`（含 `nosniff`、`DENY`、`no-store`、`X-Server-Time`）
     - `GET /` → `200`（正常輸出前端 HTML）
     - `GET /api/public/categorytree/rootid/0` → `200`（回傳 18 筆分類）
     - `GET /api/public/auctionlist/cid/0?status=Active&limit=5&skip=0` → `200`（5 筆、`X-Total-Count: 7`）；`limit=201` → `422`
     - `POST /api/auth/login` + `GET /api/auth/me` → `200`、回傳 `HttpOnly` Cookie 並通過 `admin/Admin` 身分驗證
  4. **重啟持久化與冪等性檢查**：執行 `docker compose restart db` → `docker compose run --rm db-init`，確認 `mssql_data` Volume 保留既有 `19` 列分類資料並印出 **`偵測到已有 19 個分類，略過 05_seed.sql（保留既有資料）`**（測試結束後已以 `docker compose down -v` 清除暫時測試容器與 Volume）。

### 4.2 資料庫查詢效能檢核（SQL Server `STATISTICS IO / TIME`）

於 `AuctionDB_Perf`（**1,219 筆拍賣、9,274 筆出價、5,180 則留言、22,168 筆失敗出價**）實測唯讀查詢：

| 檢視表查詢 | Logical Reads（邏輯讀取頁數） | 耗時 | 設計佐證 |
| :--- | :--- | :--- | :--- |
| `vd_auctionlist` (`Active`, `EndTime`, `TOP 200`) | `Worktable = 0`（零磁碟 Sort）、`Auction = 21`、`Item = 80`、`Category = 4` | `CPU = 0 ms`, **`elapsed = 13 ms`** | `IX_Auction_Status_Paused_EndTime` 與 `IX_ItemImage_Approved_Cover` 覆蓋索引免除 Key Lookup 與 Sort 溢寫；反正規化欄位免去跨表聚合 `COUNT`。 |
| `vd_bidhistory` (`aid = 1`, `Amount DESC`, `TOP 200`) | `Bid = 2`、`Auction = 2` | `CPU = 0 ms`, **`elapsed = 1 ms`** | 覆蓋索引精準 `Index Seek`，`1 ms` 完成單場透明出價歷史與帳號遮罩查詢。 |

- **自動化整合測試**：`python -m pytest -v -p no:logging` → **`24 passed, 0 failed, 0 skipped`**（14 項規則／併發／相容／分頁／分類樹 + 10 項資安與合併管理防護）。

---

## 五、每週實作目錄（W01–W12）

<a id="w01"></a>

### W01：FastAPI 專案架構與基礎 API

- **學習目標**：建立可延續開發的 FastAPI 分層骨架、OpenAPI Swagger 與嚴格輸入驗證及版控忽略規則。
- **本專案實作重點與對應檔案**：
  - 於 [`app/main.py`](app/main.py) 暴露 `/api/health` 與 `/api/docs`（Swagger UI），並以 [`main.py`](main.py) 提供跨目錄可攜啟動入口；
  - 於 [`app/schemas.py`](app/schemas.py) 定義 16 個 Pydantic 輸入驗證模型，錯誤型別統一由 `validation_error_handler` 回傳 `HTTP 422`；
  - [`requirements.txt`](requirements.txt) 鎖定核心依賴，[`.gitignore`](.gitignore) 忽略 `venv/`、`.env`、`*.log` 並透過 `!.env.example` 保留 [`.env.example`](.env.example)。
- **驗收標準**：
  - [x] `/api/docs` 正常開啟並顯示全站 34 條定義路由
  - [x] `POST` 請求傳入錯誤型別／缺漏欄位穩定回傳 `422` 與欄位清單
  - [x] `.gitignore` 與 `!.env.example` 正確保護機密且保留範本
- **實作心得**：先訂好 `core/`、`routers/`、`schemas.py` 責任邊界與 `.gitignore` 白名單，後續疊加安全或高併發功能時不需反覆重組架構。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w02"></a>

### W02：資料庫安裝與連線

- **學習目標**：完成本機 SQL Server 2022 Express 建庫、TCP/1433 固定埠與 Python ODBC 安全連線，且密鑰不進程式碼。
- **本專案實作重點與對應檔案**：
  - 本專案採 **Microsoft SQL Server 2022 Express**（非課綱 PostgreSQL 範例），設定指引整理於 [`docs/01_環境架設指南.md`](docs/01_環境架設指南.md)；
  - [`app/core/config.py`](app/core/config.py) 透過 `dotenv` 讀取 `.env` 內的 `DB_SERVER`、`DB_NAME`、`DB_USER`、`DB_PASSWORD` 與 `JWT_SECRET_KEY`，缺漏或金鑰過短立即中止啟動；
  - [`app/core/db.py`](app/core/db.py) 以 SQLAlchemy + `pyodbc`（`ODBC Driver 18 for SQL Server`、`isolation_level="AUTOCOMMIT"`）連線至預設 `AuctionDB`。
- **驗收標準**：
  - [x] `GET /api/health` 實際查詢 `dbo.vd_category` 並回傳 `200 {"status": "ok"}`
  - [x] 資料庫密碼與 `JWT_SECRET_KEY` 統一置於 `.env`，不寫死於原始碼或 Git 歷史
  - [x] 透過 [`sql/CreateAuctionDB.bat`](sql/CreateAuctionDB.bat) 與 [`scripts/init_db.py`](scripts/init_db.py) 一鍵驗證連線與建庫
- **實作心得**：應用程式專屬低權限帳號（`auction_api`）與 `.env` 隔離切換（`AuctionDB` vs `AuctionDB_Perf`）是防止測資與展示資料互相污染的基礎。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w03"></a>

### W03：Run FastAPI as Web App and API

- **學習目標**：以 FastAPI 單一服務同時提供靜態前端 Web App（`/`）與後端 API（`/api/*`），並排除瀏覽器快取干擾。
- **本專案實作重點與對應檔案**：
  - [`main.py`](main.py) 與 [`run.bat`](run.bat) 支援跨目錄執行、預設監聽 `0.0.0.0:7777` 供區網測試存取；
  - [`app/main.py`](app/main.py) 先載入 `/api/health` 與 6 個 `/api` Routers，最後才 `app.mount("/", StaticFiles(..., html=True))` 掛載 [`web/`](web/index.html) 避免靜態目錄攔截 API；
  - 針對 Browser HTTP Cache：[`SecurityHeadersASGIMiddleware`](app/main.py) 強制送出 `Cache-Control: no-store, no-cache, must-revalidate, max-age=0`，[`web/index.html`](web/index.html) 對 `/style.css?v=6` 與 `/app.js?v=6` 加上版本查詢參數（開發亦可開無痕或 DevTools `Disable cache`）。
- **驗收標準**：
  - [x] 區網 IP 與 `http://127.0.0.1:7777` 可同時正常開啟前端頁與 Swagger `/api/docs`
  - [x] `/`、`app/routers/*` 與 `/api/*` 路由優先順序與快取更新行為皆經跨目錄實測驗證
- **實作心得**：在 Starlette 中 `/` StaticFiles 會捕捉所有無對應路由的請求（包含錯誤 HTTP Method 回 `405`），因此 StaticFiles 必須最後註冊，且靜態資源檔版本參數與 `no-store` 標頭能避免測試看到舊 JS。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w04"></a>

### W04：CRUD API 完整實作

- **學習目標**：打通 `HTTP Router → Schema 驗證 → Core/DB → Stored Procedure/View` 完整路徑，實作符合 REST 語意與狀態碼之 CRUD。
- **本專案實作重點與對應檔案**：
  - 個人設備完整 CRUD：[`GET/POST /api/me/devices`](app/routers/me.py) 與 [`DELETE /api/me/devices/{device_id}`](app/routers/me.py)；
  - 拍賣與交易操作：[`app/routers/auctions.py`](app/routers/auctions.py)（刊登、出價、留言、取消、結標、檢舉）、[`app/routers/deals.py`](app/routers/deals.py)（完成／棄標）與 [`app/routers/admin.py`](app/routers/admin.py)（合併後之 `PATCH /api/admin/members/{member_id}`、圖片與檢舉審核）；
  - 精準 HTTP 狀態碼設計：`201` 建立資源、`400` 格式誤值、`403` 權限／自己出價、`404` 查無或 `IsTest=1`、`409` 業務規則衝突（加價不足／暫停中）、`422` Schema 驗證失敗。
- **驗收標準**：
  - [x] 各類資源之新增、讀取、部分更新（`PATCH`）與刪除端點全數通過整合測試
  - [x] 找不到資料與違反商業邏輯分別精準回傳 `404` 與 `409`，不誤回 `200` 或 `500`
- **實作心得**：將商規寫進具交易鎖的預存程序（`THROW 50xxx`）再統一翻譯成 HTTP 狀態碼，能讓競標與交易檢查在併發情境下同樣可靠。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w05"></a>

### W05：關聯式設計：View（解 N+1 與最小權限）

- **學習目標**：從 `TravelTest` 樹狀關聯延伸設計正規化 1:N / M:N 資料表，並以 Database Views 一次解決 N+1 查詢與最小授權問題。
- **本專案實作重點與對應檔案**：
  - [`sql/01_tables.sql`](sql/01_tables.sql) 建構 `19` 張正規化資料表（含 `Category.ParentID/IDPath` 樹狀目錄、`Bid` / `AuctionComment` / `ItemImage` 之 1:N 關聯、以及 `ItemSpec` / `CategorySpec` / `CompatibilityRule` 之 M:N 中介表）；
  - [`sql/02_views.sql`](sql/02_views.sql) 建立 `21` 個 `vd_*` View：預先 JOIN 商品、分類與核准封面圖（`IX_ItemImage_Approved_Cover`），加上反正規化 `BidCount`/`CommentCount` 及 [`query_public_child`](app/core/db.py) 單往返多結果集查詢，完全消滅 N+1 問題。
- **驗收標準**：
  - [x] `vd_categorytree` 含各分類遞迴展開與即時進行中商品數 `ActiveCount`
  - [x] `STATISTICS IO` 實測 `vd_auctionlist` 僅 `Worktable = 0`、`13 ms` 完成 200 筆清單讀取
- **實作心得**：SQL View 搭配覆蓋索引（`INCLUDE` 欄位）與寫入端同步更新計數，讓列表頁免除多次回表與迴圈 N+1 查詢，比單純 ORM 關聯更易壓低高併發延遲。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w06"></a>

### W06：身份驗證（JWT / OAuth2 & RBAC/BOLA）

- **學習目標**：實作密碼安全雜湊、JWT 簽發與 `HttpOnly` Cookie 傳輸、RBAC 角色管理與防範 BOLA 水平越權。
- **本專案實作重點與對應檔案**：
  - [`app/core/security.py`](app/core/security.py)：採 `bcrypt` 加鹽雜湊與防計時攻擊假比對、固定 `HS256` 簽發／驗證 JWT（含 `sub`/`role`/`iss`/`iat`/`exp`）、IP 登入失敗節流（`LoginThrottle`）；
  - [`app/routers/auth.py`](app/routers/auth.py)：`/login` 寫入 **`HttpOnly; SameSite=Lax`** Cookie（避免 XSS 自 `localStorage` 竊取），同時回傳 Bearer Token 供 API 工具測試；
  - 雙層權限驗證：`get_current_member` 驗簽後再查 `sp_GetMemberByID` 確認未停權（並於 `PATCH /api/admin/members/{id}` 立即失效快取）、`/api/me/*` 只信任 JWT `MemberID`、`require_admin` 保護後台及 `IsTest=1` 測試商品。
- **驗收標準**：
  - [x] 無 Token／竄改 JWT 回傳 `401`，一般會員存取管理／測試商品回傳 `403`/`404`
  - [x] 停權立即阻斷後續 `/api/auth/me` 與操作，[`tests/test_security.py`](tests/test_security.py) 10 項全通過
- **實作心得**：JWT 雖支援無狀態擴展，但搭配短期 DB `Active` 狀態查驗與主動快取失效，才能兼顧效能與管理員即時停權的安全性。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w07"></a>

### W07：EER Model and AI Gen Data

- **學習目標**：將系統依業務領域正規化設計為完整 EER 模型，並以腳本與 AI 協作生成展示資料與壓測大樣本資料。
- **本專案實作重點與對應檔案**：
  - 19 張表切分四大業務域：核心競標交易域（`Member`/`Role`/`Item`/`Auction`/`Bid`/`Deal`）、分類規格域（`Category`/`SpecDefinition`/`CategorySpec`/`ItemSpec`）、相容引擎域（`MemberDevice`/`DeviceSpec`/`CompatibilityRule`/`SpecSynonym`）與審核稽核域（`ItemImage`/`AuctionComment`/`Report`/`AuditLog`/`BidFailureLog`）；
  - 兩層級種子與壓測資料：[`sql/05_seed.sql`](sql/05_seed.sql) 匯入 18 個實質分類（不含根節點 `0`）、規格同義詞、規則、5 組 Demo 帳號與 14 筆展示拍賣；[`perf/seed_perf_db.py`](perf/seed_perf_db.py) 另於隔離庫 `AuctionDB_Perf` 產生 120 壓測用戶、1,219 拍賣、9,274 出價與 5,180 則留言供壓力測試。
- **驗收標準**：
  - [x] 外鍵約束（`FK`）與業務不變量（`UX_Auction_Item_Active`、`UNIQUE (AuctionID, Amount)`）於 16,000 筆搶標風暴後仍零誤差
  - [x] 展示庫（`AuctionDB`）與壓測庫（`AuctionDB_Perf`）嚴格隔離
- **實作心得**：先規範好 EER 領域邊界與同義詞資料表（`SpecSynonym`），AI 產生的測資（例如 `B850`/`4070ts`/`A7CR`）與壓測腳本才能真正驗證現實場景而非空泛假資料。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w08"></a>

### W08：Schema and Reuse Data Views

- **學習目標**：透過資料庫權限隔離建立縱深防禦邊界，並設計可重用（Reuse）的檢視表與查詢函式服務多個端點。
- **本專案實作重點與對應檔案**：
  - [`sql/04_security.sql`](sql/04_security.sql)：應用帳號 `auction_api`（隸屬 `api_role`）對所有底層 `dbo` 資料表**零直接讀寫權限**，僅動態授予 `SELECT ON dbo.vd_*`（21 Views）與 `EXECUTE ON dbo.sp_*`（27 SPs；內部 `usp_*` 不授權），靠 Ownership Chaining 完成安全寫入；
  - [`app/routers/public.py`](app/routers/public.py)：將 12 種公開查詢資源收斂於單一端點 `GET /api/public/{method}/{arg}/{id}`，結合 `method > arg > integer id` 三層白名單與 [`query_view()`](app/core/db.py) 重複利用全部公開 `vd_*` Views；前端 [`web/app.js`](web/app.js) 亦統一重用 `vd_categorytree` 消除重複請求。
- **驗收標準**：
  - [x] `api_role` 經 `sys.database_permissions` 驗證精準僅具 `48` 項授權（21 Views + 27 SPs）
  - [x] SQL injection、非法 `method`／`arg` 參數與敏感欄位外洩測試全數通過
- **實作心得**：在 SQL 層把「可讀表與欄位」以 `vd_*` 封裝並徹底收回底層 Table 權限，即使應用層出現未預期參數拼裝瑕疵，也不會洩漏 `PasswordHash` 或隱藏底價金額。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w09"></a>

### W09：進階查詢：分頁、篩選、搜尋

- **學習目標**：實作支援動態篩選、安全排序、關鍵字搜尋與上限防護之分頁查詢，並評估大資料量效能瓶頸。
- **本專案實作重點與對應檔案**：
  - [`GET /api/public/auctionlist/cid/{id}`](app/routers/public.py) 支援組合 `status`（`Active`/`Sold`/`Unsold`）、`sort`（白名單字典 `AUCTION_SORTS` 映射 SQL `ORDER BY`）、`search`、`skip` 與 `limit (1..200)`；
  - [`query_auctionlist_page`](app/core/db.py) 先對 `_` / `%` / `[` / `\` 進行 `_escape_like()` 跳脫再參數化查詢，並以 T-SQL 視窗函數 `COUNT(*) OVER()` + `OFFSET :_skip ROWS FETCH NEXT :_limit ROWS ONLY` 一次取回本頁資料與 `X-Total-Count` Header。
- **驗收標準**：
  - [x] 組合篩選、排序、搜尋、`skip`/`limit` 與跨頁 `X-Total-Count` 正確無誤（`test_auctionlist_pagination_search_and_limit_guard`）
  - [x] 超過上限（如 `limit=201`、`skip=-1`）及非法查詢值自動回傳 `422`；非 Admin 搜尋無法看到 `IsTest=1` 商品
- **實作心得**：白名單排序搭配 `LIKE ... ESCAPE '\'` 參數化可同時兼顧彈性查詢與防注入；當資料達百萬筆以上時，應將 `OFFSET` 與前置 `%keyword%` 演進為 Keyset Cursor 分頁及 SQL Server Full-Text Index。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w10"></a>

### W10：錯誤處理、Logging、Middleware

- **學習目標**：建立全系統統一 JSON 錯誤規範、無阻塞請求追蹤 Middleware、稽核紀錄機制與高併發安全日誌設計。
- **本專案實作重點與對應檔案**：
  - [`app/core/errors.py`](app/core/errors.py) 與 [`_translate`](app/core/db.py)：將預存程序 `THROW 50xxx` 商業例外轉換為一致的 HTTP `400`/`403`/`404`/`409` JSON（大幅跳價失標回傳 `OUTBID_RAPID_JUMP`、`prev_bid_delta_ms` 與 `latest_auction`）；系統意外錯誤由 `unhandled_error_handler` 攔截只記錄伺服端 `log.exception` 並回傳安全 `500` 訊息；
  - [`SecurityHeadersASGIMiddleware`](app/main.py) 以純 ASGI（避開 `BaseHTTPMiddleware` 開銷）注入安全標頭、`X-Server-Time` 與請求耗時 Log（支援 `ENABLE_REQUEST_LOG=false` 供壓測切換）；
  - 業務重要紀錄（`AuditLog` 與 `BidFailureLog`）分別在業務交易內寫入或透過事件驅動 [`GroupCommitFailureBatcher`](app/core/bid_gate.py) (`sp_RecordBidFailuresBatch`) 持久化，全程不記錄密碼或 JWT。
- **驗收標準**：
  - [x] 所有 API 錯誤格式一致，未預期例外不洩漏 traceback 與 SQL 字串
  - [x] `D4c` 16,000 筆搶標風暴下達成 1:1 失標記錄持久化且無日誌阻塞
- **實作心得**：非關鍵 HTTP Request Log 可依環境開關調節，但與出價失敗、帳號異動有關的稽核軌跡不能依賴容易遺失的單機記憶體 BackgroundTasks，須透過交易內提交或批次交易寫入確保可追溯。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w11"></a>

### W11：Docker 化

- **學習目標**：將 FastAPI 應用與 SQL Server 資料庫容器化並以 Docker Compose 編排，確保可攜性、非 root 執行與資料庫持久化。
- **本專案實作重點與對應檔案**：
  - [`Dockerfile`](Dockerfile)：鎖定 `python:3.12-slim-bookworm`、安裝微軟 `msodbcsql18` 驅動、複製 `main.py` / `app/` / `web/` / `sql/` / `scripts/`、建立非 root 使用者 `appuser` 執行 Uvicorn（不啟用 `--reload`）；
  - [`docker-compose.yml`](docker-compose.yml) 與 [`scripts/init_db.py`](scripts/init_db.py)：編排 `db`（`mcr.microsoft.com/mssql/server:2022-latest` + `mssql_data` volume，預設映射宿主 `${MSSQL_HOST_PORT:-11433}:1433` 避開本機 `SQLEXPRESS`）→ `db-init`（健康檢查通過後冪等建庫，若已有分類則跳過 `05_seed.sql`）→ `api`（`7777:7777`，密鑰由環境變數注入並修正為 `AUTH_COOKIE_SECURE`）。
- **驗收標準**：
  - [x] 於本機 Docker Engine `29.10.2` / Compose `v5.8.1` 實測 `docker compose up --build -d` 全容器 `healthy`（`db-init` `Exited (0)`）
  - [x] 通過 `/api/health`、Web UI、`categorytree`、`X-Total-Count` 分頁與 `HttpOnly` 登入 Smoke Test
  - [x] 實測 `restart db` 後重跑 `db-init` 正確保留既有資料並略過種子重建
- **實作心得**：實機跑過容器才能抓到「浮動 `python:3.12-slim` 可能編不出舊版 Debian ODBC repo」、「`COOKIE_SECURE` 命名不一致」與「本機 1433 撞埠」三項細節問題。
- [↑ 回到 W01–W12 總覽](#w-overview)

---

<a id="w12"></a>

### W12：部署與整合專題

- **學習目標**：收斂整合前端、API、資料庫、CI 自動化測試、資安上線審查與跨環境啟動能力，完成完整可展示專案。
- **本專案實作重點與對應檔案**：
  - 消除跨機障礙與硬編路徑：新增 [`main.py`](main.py) 與重寫 portable [`run.bat`](run.bat) / [`start.bat`](start.bat) / [`sql/CreateAuctionDB.bat`](sql/CreateAuctionDB.bat) / [`perf/run_perf.bat`](perf/run_perf.bat)，並清除文件內所有個人本機絕對路徑（全專案掃描 `ZERO_USER_PATHS_FOUND`）；
  - 自動化測試與 CI 守護：[`tests/test_auction_rules.py`](tests/test_auction_rules.py)（14 項）+ [`tests/test_security.py`](tests/test_security.py)（10 項），以及 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 於每次推送自動啟動 SQL Server 2022 容器並跑完全套測試；
  - API 審查與收斂：完成 34 條路由 / 45 項端點盤點，合併 `PATCH /api/admin/members/{member_id}` 並消除 [`web/app.js`](web/app.js) 重複 `/category/pcid/0` 請求，同時整理正式版部署前資安清單（TLS/HTTPS、`AUTH_COOKIE_SECURE=true`、`DEBUG=false`、收斂 CORS、前置 Rate Limiting 與停用測試用 Admin 端點）。
- **驗收標準**：
  - [x] `.\venv\Scripts\pytest.exe -v -p no:logging` 全套 **24/24 通過**
  - [x] 上層非專案目錄實測 `python main.py` 與 `run.bat` 皆成功啟動並通過健康與分類樹檢查
  - [x] Demo 展示庫已還原乾淨起始資料，完整可對外展示與跨機部署
- **實作心得**：確保任何人在另一台電腦複製 Repo、跑過測試、用一行指令（`python main.py`、`run.bat` 或 `docker compose up`）就能穩定啟動與驗證。
- [↑ 回到 W01–W12 總覽](#w-overview)
