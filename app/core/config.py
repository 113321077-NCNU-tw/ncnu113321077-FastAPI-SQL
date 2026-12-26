"""集中讀取設定（.env）。密碼、金鑰一律不寫在程式碼裡。"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]      # 專案根目錄
load_dotenv(BASE_DIR / ".env")


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _build_cors_origins() -> list[str]:
    origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
    codespace = os.getenv("CODESPACE_NAME", "").strip()
    domain = os.getenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "").strip()
    if codespace and domain:
        port = os.getenv("APP_PORT", "7777").strip() or "7777"
        cs_origin = f"https://{codespace}-{port}.{domain}"
        if cs_origin not in origins:
            origins.append(cs_origin)
    return origins


class Settings:
    # 資料庫（API 專用帳號：只能 SELECT vd_* views、EXECUTE sp_* procedures）
    DB_DRIVER = os.getenv("DB_DRIVER", "ODBC Driver 18 for SQL Server")
    DB_SERVER = os.getenv("DB_SERVER", "localhost")
    DB_PORT = int(os.getenv("DB_PORT", "1433"))
    DB_NAME = os.getenv("DB_NAME", "AuctionDB")
    DB_USER = os.getenv("DB_USER", "")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")
    DB_TRUST_CERT = os.getenv("DB_TRUST_CERT", "yes")   # 本機自簽憑證用 yes；正式環境應改 no 並安裝正式憑證

    # JWT
    JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "")
    JWT_ISSUER = "auction-api"
    ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "120"))
    AUTH_COOKIE_NAME = "access_token"
    AUTH_COOKIE_SECURE = _bool("AUTH_COOKIE_SECURE", False)   # https 部署時一定要 true

    # 效能與連線池（可由環境變數覆寫）
    DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "12"))
    DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "12"))
    DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "60"))
    DB_POOL_PRE_PING = _bool("DB_POOL_PRE_PING", False)
    DB_POOL_RECYCLE_SEC = int(os.getenv("DB_POOL_RECYCLE_SEC", "1800"))
    ANYIO_THREAD_LIMIT = int(os.getenv("ANYIO_THREAD_LIMIT", "60"))
    AUCTIONLIST_CACHE_TTL_SEC = float(os.getenv("AUCTIONLIST_CACHE_TTL_SEC", "15.0"))

    # 其他
    DEBUG = _bool("DEBUG", False)       # true 才會在錯誤回應中顯示 SQL 細節（只能在開發時用）
    CORS_ORIGINS = _build_cors_origins()
    CLOSE_JOB_INTERVAL_SEC = int(os.getenv("CLOSE_JOB_INTERVAL_SEC", "5"))
    ENABLE_REQUEST_LOG = _bool("ENABLE_REQUEST_LOG", True)
    ENABLE_CLOSE_JOB = _bool("ENABLE_CLOSE_JOB", True)
    ENABLE_TTL_CACHE = _bool("ENABLE_TTL_CACHE", True)
    ENABLE_BID_GATE = _bool("ENABLE_BID_GATE", True)
    ENABLE_EDGE_FASTPATH = _bool("ENABLE_EDGE_FASTPATH", True)
    PREWARM_PUBLIC_CACHE = _bool("PREWARM_PUBLIC_CACHE", False)
    BID_GATE_SHM_NAME = os.getenv("BID_GATE_SHM_NAME", "").strip()
    DETAIL_CACHE_TTL_SEC = float(os.getenv("DETAIL_CACHE_TTL_SEC", "300.0"))
    WEB_DIR = BASE_DIR / "web"


settings = Settings()

if len(settings.JWT_SECRET_KEY) < 32:
    raise RuntimeError("JWT_SECRET_KEY 未設定或太短（至少 32 字元），請檢查 .env")
if not settings.DB_USER or not settings.DB_PASSWORD:
    raise RuntimeError("DB_USER / DB_PASSWORD 未設定，請檢查 .env")
