"""競標交易平台 FastAPI 進入點
- /api/...     ：REST API（Swagger：/api/docs）
- /            ：網頁前端（web/ 資料夾，只開放 .html .css .js 等靜態檔）
- 背景工作      ：每 N 秒呼叫 sp_CloseExpiredAuctions 結標（SQL Express 沒有 SQL Agent）
"""
import asyncio
import contextlib
import ctypes
import json
import logging
import os
import time
from urllib.parse import parse_qsl

import anyio

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .core.bid_gate import bid_gate, failure_batcher
from .core.config import settings
from .core.db import call_sp_one, fast_json_bytes, query_view
from .core.errors import AppError
from .core.security import try_get_cached_active_member
from .core.shm_gate import shm_hub
from .routers import admin, auctions, auth, deals, me, public

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


async def close_expired_auctions_job():
    """定時結標。多個 worker 同時跑也安全：usp_CloseAuction 會鎖住該場拍賣並重新檢查狀態。"""
    while True:
        try:
            row = await run_in_threadpool(call_sp_one, "sp_CloseExpiredAuctions")
            if row.get("ClosedCount"):
                if shm_hub is not None:
                    shm_hub.bump_list_version()
                log.info("結標 %s 場拍賣", row["ClosedCount"])
        except Exception:                      # noqa: BLE001 - 背景工作不能因為一次失敗就停止
            log.exception("close_expired_auctions_job failed")
        await asyncio.sleep(settings.CLOSE_JOB_INTERVAL_SEC)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.ANYIO_THREAD_LIMIT
    win_timer = False
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            win_timer = True
        except Exception:  # noqa: BLE001
            pass
    if settings.PREWARM_PUBLIC_CACHE:
        await run_in_threadpool(public.prewarm_public_caches)
    task = asyncio.create_task(close_expired_auctions_job()) if settings.ENABLE_CLOSE_JOB else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
        if win_timer:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:  # noqa: BLE001
                pass


app = FastAPI(
    title="競標交易平台 API",
    version="0.1.0",
    description="電腦零件 / 影音設備 / 攝影器材 二手競標平台。所有讀取走 SQL Views、所有寫入走 Stored Procedures。",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

if settings.CORS_ORIGINS:                       # 限制 CORS：只允許自己的前端網域
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )


class SecurityHeadersASGIMiddleware:
    """Pure ASGI 安全標頭與伺服器時間中介層，避免 BaseHTTPMiddleware 的 task group 開銷。"""

    _SEC_HEADERS = (
        (b"x-content-type-options", b"nosniff"),
        *((() if os.getenv("CODESPACE_NAME", "").strip() else ((b"x-frame-options", b"DENY"),))),
        (b"referrer-policy", b"same-origin"),
        (b"cache-control", b"no-store, no-cache, must-revalidate, max-age=0"),
    )

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        is_api = path.startswith("/api/")
        track_time = is_api and settings.ENABLE_REQUEST_LOG
        start = time.perf_counter() if track_time else 0.0

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                headers.extend(self._SEC_HEADERS)
                if is_api:
                    headers.append((b"x-server-time", str(int(time.time() * 1000)).encode("ascii")))
                    if track_time:
                        log.info(
                            "%s %s %s %.0fms",
                            scope.get("method", ""),
                            path,
                            message.get("status", 0),
                            (time.perf_counter() - start) * 1000,
                        )
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


app.add_middleware(SecurityHeadersASGIMiddleware)


def _make_replay_receive(buffered: list[dict], orig_receive):
    idx = 0

    async def replay_receive():
        nonlocal idx
        if idx < len(buffered):
            msg = buffered[idx]
            idx += 1
            return msg
        return await orig_receive()

    return replay_receive


async def _send_edge_json(send, status_code: int, raw: bytes, method: str, path: str, start: float) -> None:
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(raw)).encode("ascii")),
        *SecurityHeadersASGIMiddleware._SEC_HEADERS,
        (b"x-server-time", str(int(time.time() * 1000)).encode("ascii")),
    ]
    if settings.ENABLE_REQUEST_LOG:
        log.info("%s %s %s %.0fms", method, path, status_code, (time.perf_counter() - start) * 1000)
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": raw, "more_body": False})


async def _read_small_json_dict(receive, max_bytes: int = 4096):
    buffered: list[dict] = []
    total = 0
    too_large = False
    while True:
        msg = await receive()
        buffered.append(msg)
        if msg["type"] != "http.request":
            break
        total += len(msg.get("body", b""))
        if total > max_bytes:
            too_large = True
            break
        if not msg.get("more_body", False):
            break
    replay = _make_replay_receive(buffered, receive)
    if too_large or not buffered:
        return replay, None
    body_bytes = b"".join(m.get("body", b"") for m in buffered if m["type"] == "http.request")
    try:
        parsed = json.loads(body_bytes)
    except Exception:  # noqa: BLE001
        return replay, None
    return replay, (parsed if isinstance(parsed, dict) else None)


_COMPAT_BODY_KEYS = frozenset(("free_text", "device_category_id", "specs", "tolerance_pct"))


class HyperEdgeASGIMiddleware:
    """Raw ASGI 邊緣快速通道：
    1. 未登入 GET /api/public/... 快取命中直接返回預編碼 JSON bytes（零 FastAPI/Pydantic/DI 開銷）。
    2. 已暖身會員 POST /api/auctions/{aid}/bids 單調閘道 / 暫停競標命中時直接回傳 409。
    3. 未登入 POST /api/auctions/{aid}/compatibility/custom 內容定址快取命中直接返回 200 JSON bytes。
    其餘所有寫入、未命中與高價競標皆原封不動轉回 FastAPI。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        path = scope.get("path", "")
        want_browse = settings.ENABLE_TTL_CACHE and method == "GET" and path.startswith("/api/public/")
        is_auc_post = method == "POST" and path.startswith("/api/auctions/")
        want_bid = settings.ENABLE_BID_GATE and is_auc_post and path.endswith("/bids")
        want_compat = settings.ENABLE_TTL_CACHE and is_auc_post and path.endswith("/compatibility/custom")
        if not want_browse and not want_bid and not want_compat:
            await self.app(scope, receive, send)
            return

        has_origin = False
        auth_val = b""
        cookie_val = b""
        for k, v in scope.get("headers", ()):
            if k == b"origin":
                has_origin = True
            elif k == b"authorization":
                auth_val = v
            elif k == b"cookie":
                cookie_val = v
        if settings.CORS_ORIGINS and has_origin:
            await self.app(scope, receive, send)
            return

        start = time.perf_counter() if settings.ENABLE_REQUEST_LOG else 0.0

        if want_browse:
            if not auth_val and b"access_token=" not in cookie_val:
                parts = path.split("/")
                if len(parts) == 6:
                    pub_method, arg, id_str = parts[3], parts[4], parts[5]
                    spec = public.METHODS.get(pub_method)
                    if spec is not None and arg == spec[1] and id_str.isascii() and id_str.isdigit() and 1 <= len(id_str) <= 9:
                        qs = scope.get("query_string", b"")
                        status_val = None
                        sort_val = None
                        qs_ok = True
                        if qs:
                            if pub_method != "auctionlist":
                                qs_ok = False
                            else:
                                seen_keys: set[str] = set()
                                for k_q, v_q in parse_qsl(qs.decode("latin-1"), keep_blank_values=True):
                                    if k_q in seen_keys:
                                        qs_ok = False
                                        break
                                    seen_keys.add(k_q)
                                    if k_q == "status" and v_q in public.VALID_AUCTION_STATUSES:
                                        status_val = v_q
                                    elif k_q == "sort" and v_q in public.VALID_AUCTION_SORTS:
                                        sort_val = v_q
                                    else:
                                        qs_ok = False
                                        break
                        if qs_ok:
                            raw = public.try_get_cached_public_bytes(pub_method, int(id_str), status_val, sort_val)
                            if raw is not None:
                                await _send_edge_json(send, 200, raw, "GET", path, start)
                                return
            await self.app(scope, receive, send)
            return

        if want_compat:
            if not auth_val and b"access_token=" not in cookie_val:
                aid_str = path[14:-21]
                if aid_str.isascii() and aid_str.isdigit() and 1 <= len(aid_str) <= 9:
                    aid = int(aid_str)
                    if aid >= 1:
                        replay, parsed = await _read_small_json_dict(receive)
                        if parsed is not None and parsed.keys() <= _COMPAT_BODY_KEYS and parsed.get("specs") in (None, []):
                            ft_raw = parsed.get("free_text", "")
                            dev_raw = parsed.get("device_category_id")
                            tol_raw = parsed.get("tolerance_pct", 0.0)
                            ft_ok = isinstance(ft_raw, str) and len(ft_raw) <= 1000
                            dev_ok = dev_raw is None or (isinstance(dev_raw, int) and not isinstance(dev_raw, bool) and dev_raw >= 0)
                            tol_ok = isinstance(tol_raw, (int, float)) and not isinstance(tol_raw, bool) and 0.0 <= float(tol_raw) <= 20.0
                            if ft_ok and dev_ok and tol_ok:
                                raw = auctions.try_get_cached_compat_custom_bytes(
                                    aid,
                                    ft_raw.strip(),
                                    int(dev_raw or 0),
                                    float(tol_raw),
                                )
                                if raw is not None:
                                    await _send_edge_json(send, 200, raw, "POST", path, start)
                                    return
                        await self.app(scope, replay, send)
                        return
            await self.app(scope, receive, send)
            return

        # Bid fast-reject edge (includes paused gate + monotonic price gate)
        aid_str = path[14:-5]
        if aid_str.isascii() and aid_str.isdigit() and 1 <= len(aid_str) <= 9:
            aid = int(aid_str)
            if aid >= 1 and len(auth_val) > 7 and auth_val[:7].lower() == b"bearer ":
                token = auth_val[7:].decode("ascii", errors="ignore").strip()
                member = try_get_cached_active_member(token)
                if member is not None:
                    replay, parsed = await _read_small_json_dict(receive)
                    if parsed is not None:
                        amount = parsed.get("amount")
                        if isinstance(amount, int) and not isinstance(amount, bool) and 1 <= amount <= 100_000_000:
                            rej = bid_gate.check_fast_reject(
                                aid,
                                member["MemberID"],
                                member.get("RoleName") == "Admin",
                                amount,
                            )
                            if rej is not None:
                                if rej.get("paused"):
                                    await _send_edge_json(
                                        send,
                                        409,
                                        fast_json_bytes({"detail": rej["message"]}),
                                        "POST",
                                        path,
                                        start,
                                    )
                                    return
                                client = scope.get("client")
                                ip = client[0][:45] if client else None
                                item = dict(rej["item"], ip=ip)
                                failure_id, user_failure_count = await failure_batcher.record_failure(item)
                                raw_409 = fast_json_bytes(
                                    {
                                        "detail": rej["message"],
                                        "code": "OUTBID_RAPID_JUMP" if rej["is_rapid"] else "OUTBID",
                                        "bid_failed": True,
                                        "failure_id": failure_id,
                                        "user_failure_count": user_failure_count,
                                        "outbid_by_rapid_jump": rej["is_rapid"],
                                        "prev_bid_delta_ms": rej["prev_bid_delta_ms"],
                                        "price_jump_amount": rej["price_jump_amount"],
                                        "attempt_amount": rej["attempt_amount"],
                                        "latest_auction": rej["latest_auction"],
                                    }
                                )
                                await _send_edge_json(send, 409, raw_409, "POST", path, start)
                                return
                    await self.app(scope, replay, send)
                    return

        await self.app(scope, receive, send)


if settings.ENABLE_EDGE_FASTPATH:
    app.add_middleware(HyperEdgeASGIMiddleware)


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError):
    content = {"detail": exc.message}
    if exc.data:
        content.update(exc.data)
    return JSONResponse(status_code=exc.status_code, content=content)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError):
    fields = [".".join(str(p) for p in e["loc"] if p != "body") + "：" + e["msg"] for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": "輸入資料格式錯誤", "errors": fields})


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception):
    log.exception("Unhandled error", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "伺服器錯誤，請稍後再試"})   # 不洩漏 stack trace


@app.get("/api/health", tags=["系統"], summary="健康檢查（含資料庫連線）")
def health():
    query_view("vd_category", {"pcid": 0}, top=1)
    return {"status": "ok"}


for r in (public.router, auth.router, me.router, auctions.router, deals.router, admin.router):
    app.include_router(r, prefix="/api")

# 靜態網頁最後才 mount，避免攔截 /api
app.mount("/", StaticFiles(directory=settings.WEB_DIR, html=True), name="web")
