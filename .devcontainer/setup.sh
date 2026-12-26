#!/usr/bin/env bash
set -euo pipefail

cd /workspace

python -m pip install --upgrade pip
pip install --no-cache-dir -r requirements.txt

if [ ! -f .env ]; then
  JWT_SECRET="$(python -c "import secrets; print(secrets.token_hex(32))")"
  cat > .env <<EOF
DB_DRIVER=ODBC Driver 18 for SQL Server
DB_SERVER=db
DB_PORT=1433
DB_NAME=AuctionDB
DB_USER=auction_api
DB_PASSWORD=CodespaceApi#2026!Secure
DB_TRUST_CERT=yes
MSSQL_SA_PASSWORD=Codespace#StrongSa2026!
MSSQL_HOST_PORT=11433
API_HOST_PORT=7777
JWT_SECRET_KEY=${JWT_SECRET}
ACCESS_TOKEN_EXPIRE_MINUTES=120
AUTH_COOKIE_SECURE=false
APP_HOST=0.0.0.0
APP_PORT=7777
DEBUG=false
CORS_ORIGINS=http://localhost:7777,http://127.0.0.1:7777
CLOSE_JOB_INTERVAL_SEC=5
EOF
  echo "[codespaces] 已自動建立本機 .env（含隨機 JWT_SECRET_KEY，已被 .gitignore 排除）"
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

python scripts/init_db.py --server "${DB_SERVER:-db}" --port "${DB_PORT:-1433}" --reset 0 --seed 1 --wait-sec 120

echo ""
echo "=================================================================="
echo "  競標交易平台 Codespace 環境已就緒！"
echo "  啟動服務：python main.py   （自動轉發埠 7777：首頁 / 與 /api/docs）"
echo "  執行測試：pytest -v -p no:logging"
echo "=================================================================="
