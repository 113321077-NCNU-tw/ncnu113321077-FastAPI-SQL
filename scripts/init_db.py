"""跨平台 SQL Server 資料庫初始化與種子資料載入腳本（供 Docker Compose 與 CI 使用）。

依序執行 sql/00_create_database.sql ~ sql/05_seed.sql，行為對齊 sql/CreateAuctionDB.bat：
- --reset 1：先刪除既有資料庫再重建
- --reset 0（預設）：保留既有資料（冪等升級 View / SP / Security，若 Category 已有資料則略過 05_seed.sql）
- --dry-run：僅解析與驗證 6 支 SQL 腳本之變數替換與 GO 批次切割，不連線資料庫
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
SQL_DIR = BASE_DIR / "sql"
SQL_FILES = (
    "00_create_database.sql",
    "01_tables.sql",
    "02_views.sql",
    "03_procedures.sql",
    "04_security.sql",
    "05_seed.sql",
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_GO_SPLIT_RE = re.compile(r"^\s*GO\s*(?:--.*)?$", re.IGNORECASE | re.MULTILINE)


def _validate_ident(name: str, label: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"無效的 {label}：{name!r}（僅允許英數字與底線）")
    return name


def _odbc_value(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def render_sql_batches(
    sql_path: Path,
    *,
    db_name: str,
    reset_db: str,
    api_login: str,
    api_password: str,
) -> list[str]:
    """讀取單一 UTF-8 SQL 腳本、替換 sqlcmd 變數並依獨立 GO 行切割為批次。"""
    raw = sql_path.read_text(encoding="utf-8-sig")
    safe_pwd = api_password.replace("'", "''")
    rendered = (
        raw.replace("$(DBName)", db_name)
        .replace("$(ResetDB)", reset_db)
        .replace("$(ApiLogin)", api_login)
        .replace("$(ApiPassword)", safe_pwd)
    )
    if "$(" in rendered:
        unresolved = sorted(set(re.findall(r"\$\([^)]+\)", rendered)))
        raise ValueError(f"{sql_path.name} 尚有未替換的 sqlcmd 變數：{unresolved}")
    return [chunk.strip() for chunk in _GO_SPLIT_RE.split(rendered) if chunk.strip()]


def _connect(
    *,
    driver: str,
    server: str,
    port: int,
    database: str,
    user: str,
    password: str,
):
    import pyodbc

    conn_str = (
        f"DRIVER={{{driver}}};"
        f"SERVER={server},{port};"
        f"DATABASE={database};"
        f"UID={_odbc_value(user)};"
        f"PWD={_odbc_value(password)};"
        "Encrypt=yes;TrustServerCertificate=yes;APP=AuctionDBInit"
    )
    return pyodbc.connect(conn_str, autocommit=True, timeout=10)


def _exec_batches(cur, batches: list[str], filename: str) -> None:
    for idx, batch in enumerate(batches, start=1):
        try:
            cur.execute(batch)
            while cur.nextset():
                pass
        except Exception as exc:
            raise RuntimeError(f"執行 {filename} 第 {idx}/{len(batches)} 批次失敗：{exc}") from exc


def main() -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env", override=False)
    except ImportError:
        pass

    parser = argparse.ArgumentParser(description="Initialize AuctionDB schema, security role, and seed data.")
    parser.add_argument("--server", default=os.getenv("DB_SERVER", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DB_PORT", "1433")))
    parser.add_argument("--driver", default=os.getenv("DB_DRIVER", "ODBC Driver 18 for SQL Server"))
    parser.add_argument("--admin-user", default=os.getenv("MSSQL_ADMIN_USER", "sa"))
    parser.add_argument("--admin-password", default=os.getenv("MSSQL_SA_PASSWORD", ""))
    parser.add_argument("--db-name", default=os.getenv("DB_NAME", "AuctionDB"))
    parser.add_argument("--api-login", default=os.getenv("DB_USER", "auction_api"))
    parser.add_argument("--api-password", default=os.getenv("DB_PASSWORD", ""))
    parser.add_argument("--reset", choices=("0", "1"), default="0")
    parser.add_argument("--seed", choices=("0", "1"), default="1")
    parser.add_argument("--wait-sec", type=int, default=90)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    db_name = _validate_ident(args.db_name, "DBName")
    api_login = _validate_ident(args.api_login, "ApiLogin")
    api_pwd = args.api_password or ("DryRun#Placeholder2026!" if args.dry_run else "")
    if not api_pwd:
        raise SystemExit("必須設定 DB_PASSWORD 或傳入 --api-password")

    selected_files = SQL_FILES if args.seed == "1" else SQL_FILES[:-1]
    plan: list[tuple[str, list[str]]] = []
    for fname in selected_files:
        path = SQL_DIR / fname
        if not path.is_file():
            raise SystemExit(f"找不到 SQL 檔案：{path}")
        batches = render_sql_batches(
            path,
            db_name=db_name,
            reset_db=args.reset,
            api_login=api_login,
            api_password=api_pwd,
        )
        plan.append((fname, batches))

    if args.dry_run:
        for fname, batches in plan:
            print(f"[dry-run] {fname}: {len(batches)} batches OK")
        return 0

    if not args.admin_password:
        raise SystemExit("必須設定 MSSQL_SA_PASSWORD 或傳入 --admin-password")

    deadline = time.monotonic() + max(5, args.wait_sec)
    last_err: Exception | None = None
    master_conn = None
    while time.monotonic() < deadline:
        try:
            master_conn = _connect(
                driver=args.driver,
                server=args.server,
                port=args.port,
                database="master",
                user=args.admin_user,
                password=args.admin_password,
            )
            cur = master_conn.cursor()
            cur.execute("SELECT 1")
            cur.close()
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if master_conn is not None:
                try:
                    master_conn.close()
                except Exception:  # noqa: BLE001
                    pass
                master_conn = None
            time.sleep(2.0)

    if master_conn is None:
        raise SystemExit(f"無法在 {args.wait_sec}s 內連上 SQL Server ({args.server}:{args.port}): {last_err}")

    try:
        cur = master_conn.cursor()
        _exec_batches(cur, plan[0][1], plan[0][0])
        cur.close()
        print(f"[init_db] {plan[0][0]} 完成 (DB={db_name}, ResetDB={args.reset})")
    finally:
        master_conn.close()

    db_conn = _connect(
        driver=args.driver,
        server=args.server,
        port=args.port,
        database=db_name,
        user=args.admin_user,
        password=args.admin_password,
    )
    try:
        cur = db_conn.cursor()
        for fname, batches in plan[1:]:
            if fname == "05_seed.sql":
                cur.execute("SELECT COUNT(*) FROM dbo.Category;")
                cat_count = int(cur.fetchone()[0])
                if cat_count > 0:
                    print(f"[init_db] 偵測到已有 {cat_count} 個分類，略過 {fname}（保留既有資料）")
                    continue
            _exec_batches(cur, batches, fname)
            print(f"[init_db] {fname} 完成 ({len(batches)} batches)")
        cur.close()
    finally:
        db_conn.close()

    print(f"[init_db] 資料庫 {db_name} 初始化成功！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
