"""資料庫存取層：API 只做兩件事
   1. query_view()：SELECT vd_* views（讀取）
   2. call_sp()   ：EXEC sp_* stored procedures（寫入與商業規則）
所有值一律用「參數化查詢」傳入，不把使用者輸入接進 SQL 字串 → 防 SQL injection。
（對照課程 db_mssql.py：課程版用 f-string 組 SQL，資安設計投影片第 27~29 頁示範了它的風險）
"""
import datetime
import decimal
import json
import logging
import re
from typing import Any
from urllib.parse import quote_plus

import pyodbc
from fastapi import Response
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from .config import settings
from .errors import AppError

log = logging.getLogger("app.db")

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SQL_APP_ERROR = re.compile(r"\((50\d{3})\)")   # SP 用 THROW 50xxx 丟出的商業規則錯誤


def _odbc_value(v: str) -> str:
    """ODBC 連線字串的值若含 ; { } 等特殊字元，要用 {} 包起來，} 要寫成 }}"""
    return "{" + v.replace("}", "}}") + "}"


def _connection_url() -> str:
    odbc = (
        f"DRIVER={{{settings.DB_DRIVER}}};"
        f"SERVER={settings.DB_SERVER},{settings.DB_PORT};"
        f"DATABASE={settings.DB_NAME};"
        f"UID={_odbc_value(settings.DB_USER)};PWD={_odbc_value(settings.DB_PASSWORD)};"
        f"Encrypt=yes;TrustServerCertificate={settings.DB_TRUST_CERT};"
        f"APP=AuctionAPI"
    )
    return "mssql+pyodbc:///?odbc_connect=" + quote_plus(odbc)


# AUTOCOMMIT：交易由 stored procedure 自己控制（BEGIN TRAN ... COMMIT）
engine = create_engine(
    _connection_url(),
    isolation_level="AUTOCOMMIT",
    pool_pre_ping=settings.DB_POOL_PRE_PING,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT,
    pool_recycle=settings.DB_POOL_RECYCLE_SEC,
)


def _clean(v):
    """DB 型別 → JSON 友善型別。DB 時間都存 UTC，加上 Z 讓前端知道是 UTC。"""
    if isinstance(v, datetime.datetime):
        return v.replace(tzinfo=datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(v, decimal.Decimal):
        return float(v)
    return v


def fast_json_bytes(data: Any) -> bytes:
    """繞過 FastAPI jsonable_encoder（所有欄位已由 _clean 轉為 JSON 原生型別）直接序列化 UTF-8 JSON bytes。"""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fast_json_response(data: Any, status_code: int = 200) -> Response:
    return Response(content=fast_json_bytes(data), status_code=status_code, media_type="application/json")


def _translate(e: DBAPIError) -> AppError:
    """把 SQL Server 的錯誤轉成 AppError。
    SP 的 THROW 50409, N'訊息' → HTTP 409 + 訊息；其他錯誤只回傳通用訊息，不洩漏 SQL 細節。"""
    raw = str(e.orig.args[1]) if getattr(e, "orig", None) is not None and len(e.orig.args) > 1 else str(e)
    m = _SQL_APP_ERROR.search(raw)
    if m:
        status = int(m.group(1)) - 50000
        msg = raw.split("[SQL Server]")[-1]
        msg = re.sub(r"\s*\(50\d{3}\)\s*(\(SQL\w+\))?\s*$", "", msg).strip()
        return AppError(status, msg)
    log.exception("Database error")
    return AppError(500, "資料庫錯誤" + (f"：{raw}" if settings.DEBUG else "，請稍後再試"))


def _run(sql: str, params: dict) -> list[dict]:
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), params)
            if not result.returns_rows:
                return []
            cols = tuple(result.keys())
            return [dict(zip(cols, (_clean(v) for v in row))) for row in result.fetchall()]
    except DBAPIError as e:
        raise _translate(e) from None


def query_public_child(
    view: str,
    aid: int,
    order_by: str,
    top: int = 200,
    check_not_test: bool = True,
) -> list[dict]:
    """單一往返批次同時檢查 IsTest 與讀取拍賣子資料（bids / comments / images / specs）。"""
    if not view.startswith("vd_") or not _IDENT.match(view):
        raise ValueError(f"invalid view name: {view}")
    aid_val = int(aid)
    if not check_not_test:
        return query_view(view, {"aid": aid_val}, order_by, top=top)

    sql = (
        "SET NOCOUNT ON; "
        "SELECT TOP (1) IsTest FROM dbo.[vd_auction_meta] WHERE [aid] = ?; "
        f"SELECT TOP ({int(top)}) * FROM dbo.[{view}] WHERE [aid] = ? ORDER BY {order_by};"
    )
    try:
        with engine.connect() as conn:
            cur = conn.connection.dbapi_connection.cursor()
            try:
                cur.execute(sql, aid_val, aid_val)
                meta = cur.fetchone()
                if meta and meta[0]:
                    raise AppError(404, "資料不存在")
                if not cur.nextset() or not cur.description:
                    return []
                cols = tuple(d[0] for d in cur.description)
                return [dict(zip(cols, (_clean(v) for v in r))) for r in cur.fetchall()]
            finally:
                cur.close()
    except pyodbc.Error as e:
        log.exception("Database error in query_public_child: %s", e)
        raise AppError(500, "資料庫錯誤" + (f"：{e}" if settings.DEBUG else "，請稍後再試")) from None


def query_auction_compat_meta(aid: int) -> tuple[int, bool, tuple[tuple[str, str | None], ...]] | None:
    """單一往返批次讀取拍賣分類、IsTest 與完整規格簽章，供內容定址相容性快取使用。"""
    aid_val = int(aid)
    sql = (
        "SET NOCOUNT ON; "
        "SELECT TOP (1) CategoryID, IsTest FROM dbo.[vd_auction_meta] WHERE [aid] = ?; "
        "SELECT SpecKey, Value FROM dbo.[vd_itemspec] WHERE [aid] = ? ORDER BY SpecKey;"
    )
    try:
        with engine.connect() as conn:
            cur = conn.connection.dbapi_connection.cursor()
            try:
                cur.execute(sql, aid_val, aid_val)
                meta = cur.fetchone()
                if meta is None:
                    return None
                specs_sig: tuple[tuple[str, str | None], ...] = ()
                if cur.nextset() and cur.description:
                    specs_sig = tuple((r[0], r[1]) for r in cur.fetchall())
                return (int(meta[0]), bool(meta[1]), specs_sig)
            finally:
                cur.close()
    except pyodbc.Error as e:
        log.exception("Database error in query_auction_compat_meta: %s", e)
        raise AppError(500, "資料庫錯誤" + (f"：{e}" if settings.DEBUG else "，請稍後再試")) from None


def query_view(view: str, where: dict | None = None, order_by: str | None = None, top: int = 200) -> list[dict]:
    """SELECT TOP (n) * FROM vd_xxx WHERE col = :value ...
    - view / 欄位名稱只能來自程式碼常數（白名單），並再用正規式檢查
    - 值一律是參數（:p0, :p1 ...）
    - order_by 只能傳程式碼裡寫死的字串，絕不能來自使用者輸入"""
    if not view.startswith("vd_") or not _IDENT.match(view):
        raise ValueError(f"invalid view name: {view}")
    clauses, params = [], {}
    for i, (col, val) in enumerate((where or {}).items()):
        if not _IDENT.match(col):
            raise ValueError(f"invalid column name: {col}")
        clauses.append(f"[{col}] = :p{i}")
        params[f"p{i}"] = val
    sql = f"SELECT TOP ({int(top)}) * FROM dbo.[{view}]"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    if order_by:
        sql += f" ORDER BY {order_by}"
    return _run(sql, params)


def _escape_like(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
        .replace("[", "\\[")
    )


def query_auctionlist_page(
    where: dict | None = None,
    order_by: str = "EndTime",
    skip: int = 0,
    limit: int = 200,
    search: str | None = None,
) -> tuple[list[dict], int]:
    """分頁與關鍵字搜尋 vd_auctionlist（回傳資料列與符合條件總筆數）。"""
    clauses, params = [], {}
    for i, (col, val) in enumerate((where or {}).items()):
        if not _IDENT.match(col):
            raise ValueError(f"invalid column name: {col}")
        clauses.append(f"[{col}] = :p{i}")
        params[f"p{i}"] = val

    if search:
        params["_search"] = f"%{_escape_like(search)}%"
        clauses.append(
            "([Title] LIKE :_search ESCAPE '\\' "
            "OR [CategoryName] LIKE :_search ESCAPE '\\' "
            "OR [SellerName] LIKE :_search ESCAPE '\\')"
        )

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params["_skip"] = max(0, int(skip))
    params["_limit"] = max(1, min(200, int(limit)))

    sql = (
        f"SELECT *, COUNT(*) OVER() AS [_TotalCount] "
        f"FROM dbo.[vd_auctionlist]{where_sql} "
        f"ORDER BY {order_by} OFFSET :_skip ROWS FETCH NEXT :_limit ROWS ONLY"
    )
    rows = _run(sql, params)
    if rows:
        total = int(rows[0]["_TotalCount"])
        for row in rows:
            row.pop("_TotalCount", None)
        return rows, total
    if params["_skip"] > 0:
        count_params = {k: v for k, v in params.items() if k not in ("_skip", "_limit")}
        cnt_rows = _run(f"SELECT COUNT(*) AS [cnt] FROM dbo.[vd_auctionlist]{where_sql}", count_params)
        return [], int(cnt_rows[0]["cnt"]) if cnt_rows else 0
    return [], 0


def call_sp(name: str, **params) -> list[dict]:
    """EXEC dbo.sp_xxx @A = :A, @B = :B ...（回傳 SP 最後 SELECT 的結果）"""
    if not name.startswith("sp_") or not _IDENT.match(name):
        raise ValueError(f"invalid procedure name: {name}")
    for k in params:
        if not _IDENT.match(k):
            raise ValueError(f"invalid parameter name: {k}")
    args = ", ".join(f"@{k} = :{k}" for k in params)
    return _run(f"SET NOCOUNT ON; EXEC dbo.[{name}] {args}", params)


def call_sp_one(name: str, **params) -> dict:
    rows = call_sp(name, **params)
    return rows[0] if rows else {}
