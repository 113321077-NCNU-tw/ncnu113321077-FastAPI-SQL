"""跨平台伺服器啟動進入點（支援任意工作目錄執行 `python main.py` 與 CLI 參數覆寫）。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT_DIR / ".env")

_REQUIRED_ENV = ("JWT_SECRET_KEY", "DB_USER", "DB_PASSWORD")


def _ensure_env_ready() -> None:
    missing = [k for k in _REQUIRED_ENV if not os.getenv(k, "").strip()]
    jwt_key = os.getenv("JWT_SECRET_KEY", "").strip()
    if missing or len(jwt_key) < 32:
        env_path = ROOT_DIR / ".env"
        example_path = ROOT_DIR / ".env.example"
        hint = (
            f"請先將 {example_path} 複製為 {env_path} 並填入 DB_USER / DB_PASSWORD / JWT_SECRET_KEY（至少 32 字元）"
            if not env_path.is_file()
            else f"請檢查 {env_path} 或環境變數，確認 {', '.join(missing or ['JWT_SECRET_KEY (>=32 字元)'])} 已正確設定"
        )
        raise SystemExit(f"[啟動中止] 環境設定未完整：{hint}")


try:
    from app.main import app  # 供 `uvicorn main:app` 匯入
except RuntimeError:
    app = None


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def main() -> None:
    parser = argparse.ArgumentParser(description="Start Auction Platform FastAPI server.")
    parser.add_argument("--host", default=os.getenv("APP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("APP_PORT") or os.getenv("PORT") or "7777"))
    parser.add_argument("--reload", dest="reload", action="store_true", default=_env_bool("APP_RELOAD", False))
    parser.add_argument("--no-reload", dest="reload", action="store_false")
    parser.add_argument("--workers", type=int, default=int(os.getenv("APP_WORKERS", "1")))
    args = parser.parse_args()

    _ensure_env_ready()
    os.chdir(ROOT_DIR)

    cs_name = os.getenv("CODESPACE_NAME", "").strip()
    cs_domain = os.getenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "").strip()
    if cs_name and cs_domain:
        cs_url = f"https://{cs_name}-{args.port}.{cs_domain}"
        print(
            "\n[Codespaces] 請開啟以下轉發網址（勿點選下方 http://0.0.0.0 連結）：\n"
            f"  前端首頁：{cs_url}/\n"
            f"  Swagger ：{cs_url}/api/docs\n",
            flush=True,
        )
    else:
        print(
            f"\n[Local] 前端首頁：http://127.0.0.1:{args.port}/\n"
            f"        Swagger ：http://127.0.0.1:{args.port}/api/docs\n",
            flush=True,
        )

    import uvicorn

    workers = 1 if args.reload else max(1, args.workers)
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        workers=workers,
        app_dir=str(ROOT_DIR),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
