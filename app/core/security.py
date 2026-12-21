"""身分驗證與授權
- 密碼：bcrypt 雜湊（DB 只存雜湊）
- 登入後簽發 JWT（HS256），放在 HttpOnly cookie；API 工具也可以用 Authorization: Bearer
- 每個需要登入的 request：驗 JWT 簽章/期限 → 再查 DB 確認帳號存在且未停權
"""
import datetime
import threading
import time
from collections import defaultdict, deque

import bcrypt
import jwt
from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings
from .db import call_sp_one
from .errors import AppError

_bearer = HTTPBearer(auto_error=False)      # 讓 Swagger UI 出現 Authorize 按鈕
_DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt(12))


# ---------------- 密碼 ----------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(12)).decode("ascii")


def verify_password(password: str, password_hash: str | None) -> bool:
    # 帳號不存在時也做一次 bcrypt 比對，讓回應時間一致 → 無法用時間差猜出哪些帳號存在
    hashed = password_hash.encode("ascii") if password_hash else _DUMMY_HASH
    ok = bcrypt.checkpw(password.encode("utf-8"), hashed)
    return ok and password_hash is not None


# ---------------- JWT ----------------
def create_access_token(member_id: int, role: str) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "sub": str(member_id),
        "role": role,
        "iss": settings.JWT_ISSUER,
        "iat": now,
        "exp": now + datetime.timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


from .cache import TTLCache

_member_cache = TTLCache(ttl_sec=30.0, maxsize=4096)
_jwt_cache = TTLCache(ttl_sec=30.0, maxsize=4096)


def _decode(token: str) -> int:
    if settings.ENABLE_TTL_CACHE:
        cached = _jwt_cache.get(token)
        if cached is not None:
            member_id, exp_ts = cached
            if time.time() < exp_ts:
                return member_id
            _jwt_cache.invalidate(token)
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=["HS256"],                 # 固定演算法，不接受 token 自己指定（防 alg=none 攻擊）
            issuer=settings.JWT_ISSUER,
            options={"require": ["sub", "exp", "iat", "iss"]},
        )
        member_id = int(payload["sub"])
        if settings.ENABLE_TTL_CACHE:
            _jwt_cache.set(token, (member_id, float(payload["exp"])))
        return member_id
    except (jwt.PyJWTError, ValueError):
        raise AppError(401, "登入已失效，請重新登入") from None


def _token_from_request(request: Request, cred: HTTPAuthorizationCredentials | None) -> str | None:
    if cred and cred.scheme.lower() == "bearer":
        return cred.credentials
    return request.cookies.get(settings.AUTH_COOKIE_NAME)


def invalidate_member_cache(member_id: int) -> None:
    _member_cache.invalidate(member_id)


def try_get_cached_active_member(token: str) -> dict | None:
    """Fast-path lookup of already-verified JWT + active member record (read-only dict)."""
    if not settings.ENABLE_TTL_CACHE or not token:
        return None
    cached_jwt = _jwt_cache.get(token)
    if cached_jwt is None:
        return None
    member_id, exp_ts = cached_jwt
    if time.time() >= exp_ts:
        _jwt_cache.invalidate(token)
        return None
    member = _member_cache.get(member_id)
    if member is None or member.get("Status") != "Active":
        return None
    return member


async def get_current_member(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict:
    token = _token_from_request(request, cred)
    if not token:
        raise AppError(401, "請先登入")
    member_id = _decode(token)                    # 先驗 JWT（不用連 DB 就能擋掉偽造/過期的 token）
    member = _member_cache.get(member_id) if settings.ENABLE_TTL_CACHE else None
    if member is None:
        member = await run_in_threadpool(call_sp_one, "sp_GetMemberByID", MemberID=member_id)
        if not member:
            raise AppError(401, "帳號不存在，請重新登入")
        if settings.ENABLE_TTL_CACHE:
            _member_cache.set(member_id, dict(member))
    else:
        member = dict(member)
    if member["Status"] != "Active":
        raise AppError(403, "帳號已停權")
    return member


async def get_optional_member(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict | None:
    if not _token_from_request(request, cred):
        return None
    try:
        return await get_current_member(request, cred)
    except AppError:
        return None


async def require_admin(member: dict = Depends(get_current_member)) -> dict:
    if member["RoleName"] != "Admin":
        raise AppError(403, "需要管理員權限")
    return member


def client_ip(request: Request) -> str | None:
    return request.client.host[:45] if request.client else None


# ---------------- 登入失敗次數限制（爆破防護，單機記憶體版） ----------------
class LoginThrottle:
    def __init__(self, max_failures: int = 10, window_sec: int = 600):
        self.max_failures = max_failures
        self.window_sec = window_sec
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float):
        q = self._fails[key]
        while q and now - q[0] > self.window_sec:
            q.popleft()

    def check(self, key: str):
        now = time.monotonic()
        with self._lock:
            self._prune(key, now)
            if len(self._fails[key]) >= self.max_failures:
                raise AppError(429, "登入失敗次數過多，請 10 分鐘後再試")

    def fail(self, key: str):
        with self._lock:
            self._fails[key].append(time.monotonic())

    def reset(self, key: str):
        with self._lock:
            self._fails.pop(key, None)


login_throttle = LoginThrottle()
