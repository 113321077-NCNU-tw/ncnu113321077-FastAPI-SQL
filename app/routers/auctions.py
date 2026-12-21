"""拍賣相關操作（需登入）：刊登、出價、留言、取消、相容性檢查、檢舉"""
import asyncio
import hashlib
import json
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from ..core.bid_gate import bid_gate, failure_batcher
from ..core.cache import AsyncSingleFlight, TTLCache
from ..core.config import settings
from ..core.db import (
    call_sp,
    call_sp_one,
    fast_json_bytes,
    fast_json_response,
    query_auction_compat_meta,
    query_view,
)
from ..core.errors import AppError
from ..core.security import client_ip, get_current_member, get_optional_member
from ..core.shm_gate import shm_hub
from ..schemas import AuctionCreateIn, BidIn, CommentIn, CustomCompatibilityIn, ReportIn
from .public import (
    invalidate_auction_detail_cache,
    invalidate_auctionlist_cache,
    invalidate_public_child_cache,
)

router = APIRouter(prefix="/auctions", tags=["拍賣"])
AID = Path(ge=1, description="拍賣編號")


@router.post("", status_code=201, summary="刊登商品並開始拍賣")
def create_auction(body: AuctionCreateIn, request: Request, member: dict = Depends(get_current_member)):
    row = call_sp_one(
        "sp_CreateAuction",
        SellerID=member["MemberID"],
        CategoryID=body.category_id,
        Title=body.title.strip(),
        Description=body.description.strip(),
        ItemCondition=body.item_condition,
        OriginalBrand=body.original_brand.strip(),
        OriginalModel=body.original_model.strip(),
        OriginalURL=body.original_url,
        StartPrice=body.start_price,
        ReservePrice=body.reserve_price,
        BidIncrement=body.bid_increment,
        DurationMinutes=body.duration_minutes,
        ExtendWindowSec=body.extend_window_sec,
        ExtendSec=body.extend_sec,
        MaxExtendCount=body.max_extend_count,
        SpecsJson=json.dumps([s.model_dump() for s in body.specs], ensure_ascii=False),
        ImagesJson=json.dumps(body.images),
        ClientIP=client_ip(request),
        IsTest=body.is_test,
        BiddingPaused=body.bidding_paused,
    )
    invalidate_auctionlist_cache()
    if shm_hub is not None:
        shm_hub.bump_list_version()
    return row


@router.post("/{aid}/bids", status_code=201, summary="出價")
async def place_bid(body: BidIn, request: Request, aid: int = AID, member: dict = Depends(get_current_member)):
    # 單調價格快速閘道 + 群組提交失標批次器；所有高價搶標與截標邊界仍由 SQL UPDLOCK+HOLDLOCK 交易驗證
    ip = client_ip(request)
    is_admin = member.get("RoleName") == "Admin"
    if settings.ENABLE_BID_GATE:
        rej = bid_gate.check_fast_reject(aid, member["MemberID"], is_admin, body.amount)
        if rej is not None:
            if rej.get("paused"):
                return fast_json_response({"detail": rej["message"]}, status_code=409)
            item = dict(rej["item"], ip=ip)
            failure_id, user_failure_count = await failure_batcher.record_failure(item)
            return fast_json_response(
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
                },
                status_code=409,
            )

    row = await run_in_threadpool(
        call_sp_one,
        "sp_PlaceBid",
        AuctionID=aid,
        BidderID=member["MemberID"],
        Amount=body.amount,
        ClientIP=ip,
    )
    if row.get("Accepted") in (False, 0):
        if settings.ENABLE_BID_GATE:
            if not bid_gate.has(aid):
                meta_rows = await run_in_threadpool(query_view, "vd_auction_meta", {"aid": aid}, None, 1)
                bid_gate.on_bid_rejected(aid, row, meta_rows[0] if meta_rows else None)
            else:
                bid_gate.on_bid_rejected(aid, row)
        is_rapid = bool(row.get("IsRapidJumpOutbid"))
        return fast_json_response(
            {
                "detail": row["Message"],
                "code": "OUTBID_RAPID_JUMP" if is_rapid else "OUTBID",
                "bid_failed": True,
                "failure_id": row["FailureID"],
                "user_failure_count": row["UserFailureCount"],
                "outbid_by_rapid_jump": is_rapid,
                "prev_bid_delta_ms": row.get("PrevBidDeltaMs"),
                "price_jump_amount": row.get("PriceJumpAmount"),
                "attempt_amount": row["AttemptAmount"],
                "latest_auction": {
                    "AuctionID": row["AuctionID"],
                    "CurrentPrice": row["CurrentPrice"],
                    "MinNextBid": row["MinNextBid"],
                    "BidIncrement": row["BidIncrement"],
                    "BidCount": row["BidCount"],
                    "EndTime": row["EndTime"],
                    "ExtendCount": row["ExtendCount"],
                    "Status": row["Status"],
                },
            },
            status_code=409,
        )

    if settings.ENABLE_BID_GATE:
        if not bid_gate.has(aid):
            meta_rows = await run_in_threadpool(query_view, "vd_auction_meta", {"aid": aid}, None, 1)
            if meta_rows:
                bid_gate.seed_from_meta(meta_rows[0], bump_meta=True)
        else:
            bid_gate.on_bid_accepted(aid, row)
    invalidate_auction_detail_cache(aid)
    invalidate_public_child_cache(aid=aid, method="bids")
    return fast_json_response(row, status_code=201)


@router.post("/{aid}/comments", status_code=201, summary="留言")
def add_comment(body: CommentIn, request: Request, aid: int = AID, member: dict = Depends(get_current_member)):
    row = call_sp_one(
        "sp_AddComment",
        AuctionID=aid,
        MemberID=member["MemberID"],
        Content=body.content.strip(),
        ClientIP=client_ip(request),
    )
    invalidate_auction_detail_cache(aid)
    invalidate_public_child_cache(aid=aid, method="comments")
    if shm_hub is not None:
        shm_hub.bump_comment_version(aid)
    return fast_json_response(row, status_code=201)


@router.post("/{aid}/cancel", summary="賣家取消拍賣（尚無人出價時）")
def cancel_auction(request: Request, aid: int = AID, member: dict = Depends(get_current_member)):
    res = call_sp_one("sp_CancelAuction", AuctionID=aid, MemberID=member["MemberID"], ClientIP=client_ip(request))
    bid_gate.invalidate(aid)
    invalidate_auction_detail_cache(aid)
    invalidate_auctionlist_cache()
    return res


@router.post("/{aid}/close", summary="觸發到期拍賣結標判定")
def close_auction(aid: int = AID, member: dict = Depends(get_current_member)):
    auc = query_view("vd_auction", {"aid": aid}, top=1)
    if not auc:
        raise AppError(404, "拍賣不存在")
    if auc[0].get("IsTest") and member.get("RoleName") != "Admin":
        raise AppError(403, "測試用商品僅限管理員操作")
    res = call_sp_one("sp_CloseAuction", AuctionID=aid)
    bid_gate.invalidate(aid)
    invalidate_auction_detail_cache(aid)
    invalidate_auctionlist_cache()
    return res


_auction_compat_meta_cache = TTLCache(ttl_sec=300.0, maxsize=8192)
_compat_result_cache = TTLCache(ttl_sec=300.0, maxsize=8192)
_compat_sf = AsyncSingleFlight()
_compat_db_sems: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _get_compat_db_sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _compat_db_sems.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _compat_db_sems[loop] = sem
    return sem


def invalidate_compat_cache(aid: int) -> None:
    _auction_compat_meta_cache.invalidate(aid)


def seed_compat_meta(
    aid: int,
    category_id: int,
    is_test: bool,
    specs_sig: tuple[tuple[str, str | None], ...],
) -> None:
    _auction_compat_meta_cache.set(aid, (category_id, is_test, specs_sig))


def _compat_digest(res_key: tuple) -> bytes:
    raw_key = json.dumps(res_key, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.blake2b(raw_key, digest_size=16).digest()


def try_get_cached_compat_custom_bytes(
    aid: int,
    free_text: str,
    device_category_id: int = 0,
    tolerance_pct: float = 0.0,
) -> bytes | None:
    if not settings.ENABLE_TTL_CACHE:
        return None
    meta = _auction_compat_meta_cache.get(aid)
    if meta is None:
        return None
    category_id, is_test, specs_sig = meta
    if is_test:
        return None
    res_key = (category_id, specs_sig, device_category_id, free_text, "[]", tolerance_pct)
    cached = _compat_result_cache.get(res_key)
    if cached is not None:
        return cached
    if shm_hub is not None:
        shared = shm_hub.read_compat(_compat_digest(res_key))
        if shared is not None:
            _compat_result_cache.set(res_key, shared)
            return shared
    return None


def _summarize_compat(details: list[dict]) -> dict:
    results = {d["Result"] for d in details}
    if not details:
        overall, summary = "無適用規則", "此商品與該設備之間沒有定義相容規則"
    elif "不相容" in results:
        overall, summary = "不相容", "至少一項規則不符合"
    elif "資料不足" in results and "相容" in results:
        overall, summary = "部分相容", "主機板／已填項目相容，惟機殼或電源等規格資料不足需確認"
    elif "資料不足" in results:
        overall, summary = "資料不足", "部分規格缺漏，無法完整判斷"
    else:
        overall, summary = "相容", "所有規則都符合"
    return {"overall": overall, "summary": summary, "details": details}


@router.get("/{aid}/compatibility", summary="器材相容性檢查（相容／不相容／資料不足）")
def check_compatibility(aid: int = AID, device_id: int = Query(ge=1), member: dict = Depends(get_current_member)):
    details = call_sp("sp_CheckCompatibility", AuctionID=aid, DeviceID=device_id, MemberID=member["MemberID"])
    return _summarize_compat(details)


@router.post("/{aid}/compatibility/custom", summary="自訂輸入器材相容性檢查（支援容錯、多語系同義詞與關鍵字偵測）")
async def check_compatibility_custom(
    body: CustomCompatibilityIn,
    aid: int = AID,
    member: dict | None = Depends(get_optional_member),
):
    free_text = body.free_text.strip()
    specs_json = json.dumps([s.model_dump() for s in body.specs], ensure_ascii=False)
    is_admin = bool(member and member.get("RoleName") == "Admin")

    if settings.ENABLE_TTL_CACHE:
        meta = _auction_compat_meta_cache.get(aid)
        if meta is None:
            meta = await run_in_threadpool(query_auction_compat_meta, aid)
            if meta is None:
                raise AppError(404, "拍賣不存在")
            _auction_compat_meta_cache.set(aid, meta)
        category_id, is_test, specs_sig = meta
        if is_test and not is_admin:
            raise AppError(403, "測試用商品僅限管理員檢視與操作")

        res_key = (category_id, specs_sig, body.device_category_id or 0, free_text, specs_json, body.tolerance_pct)
        cached = _compat_result_cache.get(res_key)
        if cached is not None:
            return Response(content=cached, media_type="application/json")
        digest = _compat_digest(res_key) if shm_hub is not None else b""
        if shm_hub is not None:
            shared = shm_hub.read_compat(digest)
            if shared is not None:
                _compat_result_cache.set(res_key, shared)
                return Response(content=shared, media_type="application/json")

        async def _load_compat() -> bytes:
            async with _get_compat_db_sem():
                again = _compat_result_cache.get(res_key)
                if again is not None:
                    return again
                if shm_hub is not None:
                    again_shm = shm_hub.read_compat(digest)
                    if again_shm is not None:
                        _compat_result_cache.set(res_key, again_shm)
                        return again_shm
                details = await run_in_threadpool(
                    call_sp,
                    "sp_CheckCompatibilityCustom",
                    AuctionID=aid,
                    DeviceCategoryID=body.device_category_id or 0,
                    FreeText=free_text,
                    SpecsJson=specs_json,
                    TolerancePct=body.tolerance_pct,
                    IsAdmin=is_admin,
                )
                raw_bytes = fast_json_bytes(_summarize_compat(details))
                _compat_result_cache.set(res_key, raw_bytes)
                if shm_hub is not None:
                    shm_hub.write_compat(digest, raw_bytes)
                return raw_bytes

        raw = await _compat_sf.do((res_key, is_admin), _load_compat)
        return Response(content=raw, media_type="application/json")

    details = await run_in_threadpool(
        call_sp,
        "sp_CheckCompatibilityCustom",
        AuctionID=aid,
        DeviceCategoryID=body.device_category_id or 0,
        FreeText=free_text,
        SpecsJson=specs_json,
        TolerancePct=body.tolerance_pct,
        IsAdmin=is_admin,
    )
    return fast_json_response(_summarize_compat(details))


@router.post("/{aid}/reports", status_code=201, summary="檢舉 / 申訴（棄標、不實商品、無效圖片…）")
def create_report(body: ReportIn, request: Request, aid: int = AID, member: dict = Depends(get_current_member)):
    return call_sp_one("sp_CreateReport", ReporterID=member["MemberID"], AuctionID=aid,
                       ReportType=body.report_type, Content=body.content.strip(), ClientIP=client_ip(request))
