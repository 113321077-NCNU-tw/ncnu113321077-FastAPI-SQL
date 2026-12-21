"""公開 API（不需登入）：GET /api/public/{method}/{arg}/{id}

沿用課程 SQL Views for FastAPI 的 URL 設計，並依「資安設計」投影片改良：
  核心設計：method > arg > type checking
  1. method 必須在白名單內（對應唯一一個 view）               → 否則 404
  2. arg 必須是該 method 綁定的唯一參數（不能拿 cid 去查 aid） → 否則 404
  3. id 必須是正整數                                         → 否則 400
  4. 值用參數化查詢傳給 DB（不是字串拼接）                    → 杜絕 SQL injection
  5. view 只包含公開欄位（最小化欄位）；TOP 限制筆數（最小化 rows）
"""
from collections import defaultdict
import logging
import re

from fastapi import APIRouter, Depends, Query, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import text

from ..core.cache import AsyncSingleFlight, TTLCache
from ..core.config import settings
from ..core.db import (
    call_sp,
    engine,
    fast_json_bytes,
    fast_json_response,
    query_auctionlist_page,
    query_public_child,
    query_view,
)
from ..core.errors import AppError
from ..core.security import get_optional_member
from ..core.shm_gate import shm_hub

_STATIC_METHODS = frozenset(("category", "categorytree", "categoryspec", "compatrules", "synonyms"))
_CHILD_CACHE_METHODS = frozenset(("specs", "images"))
_REALTIME_CHILD_METHODS = frozenset(("bids", "comments"))
_public_static_cache = TTLCache(ttl_sec=300.0, maxsize=1024)
_public_child_cache = TTLCache(ttl_sec=300.0, maxsize=8192)
_realtime_child_cache = TTLCache(ttl_sec=settings.DETAIL_CACHE_TTL_SEC, maxsize=8192)
_auction_detail_cache = TTLCache(ttl_sec=settings.DETAIL_CACHE_TTL_SEC, maxsize=8192)
_auctionlist_cache = TTLCache(ttl_sec=settings.AUCTIONLIST_CACHE_TTL_SEC, maxsize=512)
_log = logging.getLogger("app.prewarm")
_public_sf = AsyncSingleFlight()


def invalidate_auctionlist_cache() -> None:
    _auctionlist_cache.clear()
    _public_static_cache.invalidate_where(lambda k: k[0] in ("category", "categorytree"))


def invalidate_auction_detail_cache(aid: int | None = None) -> None:
    if aid is None:
        _auction_detail_cache.clear()
        return
    _auction_detail_cache.invalidate_where(lambda k: k[0] == aid)


def invalidate_public_child_cache(aid: int | None = None, method: str | None = None) -> None:
    if aid is None and method is None:
        _public_child_cache.clear()
        _realtime_child_cache.clear()
        return
    predicate = lambda k: (method is None or k[0] == method) and (aid is None or k[1] == aid)
    if method is None or method in _CHILD_CACHE_METHODS:
        _public_child_cache.invalidate_where(predicate)
    if method is None or method in _REALTIME_CHILD_METHODS:
        _realtime_child_cache.invalidate_where(predicate)

router = APIRouter(prefix="/public", tags=["公開查詢"])

# method → (view, 綁定的 arg, 預設排序, 是否只回傳單筆)
METHODS: dict[str, tuple[str, str, str, bool]] = {
    "category":     ("vd_category",      "pcid",   "SortOrder, cid", False),
    "categorytree": ("vd_categorytree",  "rootid", "IDPath",         False),
    "categoryspec": ("vd_categoryspec",  "cid",    "SortOrder, SpecKey", False),
    "auctionlist":  ("vd_auctionlist",   "cid",    "CASE WHEN Status = 'Active' THEN 0 ELSE 1 END, EndTime", False),
    "auction":      ("vd_auction",       "aid",    "aid",            True),
    "bids":         ("vd_bidhistory",    "aid",    "Amount DESC",    False),
    "comments":     ("vd_comment",       "aid",    "CreatedAt, CommentID", False),
    "images":       ("vd_itemimage",     "aid",    "SortOrder, ImageID", False),
    "specs":        ("vd_itemspec",      "aid",    "SpecKey",        False),
    "credit":       ("vd_member_credit", "mid",    "mid",            True),
    "compatrules":  ("vd_compat_rule",   "cid",    "RuleID",         False),
    "synonyms":     ("vd_spec_synonym",  "cid",    "SpecKey, CanonicalValue, SynonymID", False),
}

# auctionlist 額外的排序選項（只能從這裡選，不接受使用者自訂 SQL）
AUCTION_SORTS = {
    "ending":      METHODS["auctionlist"][2],
    "ending_soon": METHODS["auctionlist"][2],
    "newest":      "aid DESC",
    "price":       "Price DESC",
    "price_desc":  "Price DESC",
    "price_asc":   "Price ASC",
    "bids":        "BidCount DESC",
    "most_bids":   "BidCount DESC",
}
VALID_AUCTION_STATUSES = frozenset(("Active", "Sold", "Unsold"))
VALID_AUCTION_SORTS = frozenset(AUCTION_SORTS.keys())


def _child_ver_tag(method: str, aid_int: int):
    if shm_hub is None:
        return None
    dver = shm_hub.get_versions(aid_int)
    return (dver[2], shm_hub.get_global_image_version()) if method == "images" else dver[2]


def _rt_ver_tag(method: str, aid_int: int):
    if shm_hub is None:
        return None
    dver = shm_hub.get_versions(aid_int)
    return (dver[0], dver[2]) if method == "bids" else (dver[1], dver[2], shm_hub.get_global_comment_version())


def _detail_ver_tag(aid_int: int):
    if shm_hub is None:
        return None
    return (*shm_hub.get_versions(aid_int), shm_hub.get_global_comment_version())


def try_get_cached_public_bytes(
    method: str,
    aid_int: int,
    status: str | None = None,
    sort: str | None = None,
) -> bytes | None:
    """ASGI 邊緣未登入公開查詢快取直取（100% 對齊版本標籤與 TTL）。"""
    if not settings.ENABLE_TTL_CACHE:
        return None
    if method in _STATIC_METHODS:
        return _public_static_cache.get((method, aid_int))
    if method == "auctionlist":
        if settings.AUCTIONLIST_CACHE_TTL_SEC <= 0:
            return None
        list_ver = shm_hub.get_list_version() if shm_hub is not None else 0
        return _auctionlist_cache.get((aid_int, status, sort, False, list_ver))
    if method in _CHILD_CACHE_METHODS:
        cached = _public_child_cache.get((method, aid_int, False))
        return cached[1] if (cached is not None and cached[0] == _child_ver_tag(method, aid_int)) else None
    if method in _REALTIME_CHILD_METHODS:
        if settings.DETAIL_CACHE_TTL_SEC <= 0:
            return None
        cached = _realtime_child_cache.get((method, aid_int, False))
        return cached[1] if (cached is not None and cached[0] == _rt_ver_tag(method, aid_int)) else None
    if method == "auction":
        if settings.DETAIL_CACHE_TTL_SEC <= 0:
            return None
        cached = _auction_detail_cache.get((aid_int, False))
        return cached[1] if (cached is not None and cached[0] == _detail_ver_tag(aid_int)) else None
    return None


def _group_by_aid(rows: list[dict], valid_aids: set[int], cap: int | None = None) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        aid_val = int(row["aid"])
        if aid_val not in valid_aids:
            continue
        bucket = grouped[aid_val]
        if cap is None or len(bucket) < cap:
            bucket.append(row)
    return grouped


def prewarm_public_caches() -> dict[str, int]:
    """啟動期批次預熱公開唯讀快取、相容性中繼與 Active/Paused 閘道，消除冷啟動未命中。"""
    from ..core.bid_gate import bid_gate
    from .auctions import seed_compat_meta

    meta_rows = query_view("vd_auction_meta", None, "aid", top=2500)
    non_test_meta = {int(r["aid"]): r for r in meta_rows if not r.get("IsTest")}
    non_test_aids = set(non_test_meta)
    seeded_gates = 0
    for r in meta_rows:
        aid_val = int(r["aid"])
        if settings.ENABLE_BID_GATE and r.get("Status") == "Active" and not bid_gate.has(aid_val):
            bid_gate.seed_from_meta(r)
            seeded_gates += 1

    detail_rows = query_view("vd_auction", {"IsTest": False}, "aid", top=2500)
    for row in detail_rows:
        aid_val = int(row["aid"])
        _auction_detail_cache.set((aid_val, False), (_detail_ver_tag(aid_val), fast_json_bytes(row)))

    specs_by_aid = _group_by_aid(query_view("vd_itemspec", None, "aid, SpecKey", top=25000), non_test_aids)
    for aid_val in non_test_aids:
        rows = specs_by_aid.get(aid_val, [])
        _public_child_cache.set(("specs", aid_val, False), (_child_ver_tag("specs", aid_val), fast_json_bytes(rows)))
        seed_compat_meta(
            aid_val,
            int(non_test_meta[aid_val]["CategoryID"]),
            False,
            tuple((r["SpecKey"], r["Value"]) for r in rows),
        )

    images_by_aid = _group_by_aid(query_view("vd_itemimage", None, "aid, SortOrder, ImageID", top=25000), non_test_aids)
    bids_by_aid = _group_by_aid(query_view("vd_bidhistory", None, "aid, Amount DESC", top=25000), non_test_aids, cap=200)
    comments_by_aid = _group_by_aid(
        query_view("vd_comment", None, "aid, CreatedAt, CommentID", top=25000),
        non_test_aids,
        cap=200,
    )
    for aid_val in non_test_aids:
        _public_child_cache.set(
            ("images", aid_val, False),
            (_child_ver_tag("images", aid_val), fast_json_bytes(images_by_aid.get(aid_val, []))),
        )
        _realtime_child_cache.set(
            ("bids", aid_val, False),
            (_rt_ver_tag("bids", aid_val), fast_json_bytes(bids_by_aid.get(aid_val, []))),
        )
        _realtime_child_cache.set(
            ("comments", aid_val, False),
            (_rt_ver_tag("comments", aid_val), fast_json_bytes(comments_by_aid.get(aid_val, []))),
        )

    _public_static_cache.set(
        ("categorytree", 0),
        fast_json_bytes(query_view("vd_categorytree", {"rootid": 0}, "IDPath", top=200)),
    )
    _public_static_cache.set(
        ("synonyms", 0),
        fast_json_bytes(query_view("vd_spec_synonym", {"cid": 0}, "SpecKey, CanonicalValue, SynonymID", top=200)),
    )
    for cid in (11, 12, 13, 14, 15, 16, 21, 22, 23, 31, 32, 33):
        _public_static_cache.set(
            ("compatrules", cid),
            fast_json_bytes(query_view("vd_compat_rule", {"cid": cid}, "RuleID", top=200)),
        )

    list_ver = shm_hub.get_list_version() if shm_hub is not None else 0
    _auctionlist_cache.set(
        (0, "Active", "ending", False, list_ver),
        fast_json_bytes(query_view("vd_auctionlist", {"cid": 0, "IsTest": False, "Status": "Active"}, "EndTime", top=200)),
    )
    for cid in (10, 11, 12, 13, 14, 20, 30):
        _auctionlist_cache.set(
            (cid, None, None, False, list_ver),
            fast_json_bytes(query_view("vd_auctionlist", {"cid": cid, "IsTest": False}, METHODS["auctionlist"][2], top=200)),
        )

    conns = []
    try:
        n_conns = min(4, max(1, settings.DB_POOL_SIZE))
        for _ in range(n_conns):
            conn = engine.connect()
            conn.execute(text("SELECT 1"))
            conns.append(conn)
    finally:
        for conn in conns:
            conn.close()

    sample_aid = next(iter(non_test_aids), None)
    if sample_aid is not None:
        try:
            call_sp(
                "sp_CheckCompatibilityCustom",
                AuctionID=sample_aid,
                DeviceCategoryID=0,
                FreeText="AM5",
                SpecsJson="[]",
                TolerancePct=0.0,
                IsAdmin=False,
            )
        except Exception:  # noqa: BLE001
            pass

    summary = {"meta": len(meta_rows), "details": len(detail_rows), "gates_seeded": seeded_gates}
    _log.debug("Prewarmed public caches: %s", summary)
    return summary


@router.get("/{method}/{arg}/{id}", summary="公開資料查詢（例：/api/public/auctionlist/cid/10）")
async def read_public(
    method: str,
    arg: str,
    id: str,
    status: str | None = Query(None, pattern="^(Active|Sold|Unsold)$", description="只用於 auctionlist"),
    sort: str | None = Query(
        None,
        pattern="^(ending|ending_soon|newest|price|price_desc|price_asc|bids|most_bids)$",
        description="只用於 auctionlist",
    ),
    skip: int = Query(0, ge=0, le=10000, description="分頁略過筆數（只用於 auctionlist）"),
    limit: int = Query(200, ge=1, le=200, description="單頁筆數上限 1~200（只用於 auctionlist）"),
    search: str | None = Query(None, max_length=100, description="關鍵字搜尋標題／分類／賣家（只用於 auctionlist）"),
    member: dict | None = Depends(get_optional_member),
):
    spec = METHODS.get(method)
    if spec is None:
        raise AppError(404, "Method not found")
    view, bound_arg, order_by, single = spec
    if arg != bound_arg:
        raise AppError(404, "Arg not found")
    if not re.fullmatch(r"\d{1,9}", id):
        raise AppError(400, "id 必須是正整數")

    aid_int = int(id)
    is_admin = bool(member and member.get("RoleName") == "Admin")

    if settings.ENABLE_TTL_CACHE and method in _STATIC_METHODS:
        cached = _public_static_cache.get((method, aid_int))
        if cached is not None:
            return Response(content=cached, media_type="application/json")

    if method == "auctionlist":
        search_clean = search.strip() if search else None
        if skip != 0 or limit != 200 or search_clean:
            where_page: dict = {bound_arg: aid_int}
            if not is_admin:
                where_page["IsTest"] = False
            if status:
                where_page["Status"] = status
            page_order_by = order_by
            if sort:
                page_order_by = (
                    "EndTime" if (status and sort in ("ending", "ending_soon")) else AUCTION_SORTS[sort]
                )
            elif status:
                page_order_by = "EndTime"
            rows, total = await run_in_threadpool(
                query_auctionlist_page,
                where_page,
                page_order_by,
                skip,
                limit,
                search_clean,
            )
            return Response(
                content=fast_json_bytes(rows),
                media_type="application/json",
                headers={"X-Total-Count": str(total)},
            )

        list_ver = shm_hub.get_list_version() if shm_hub else 0
        list_key = (aid_int, status, sort, is_admin, list_ver)
        list_cache_on = settings.ENABLE_TTL_CACHE and settings.AUCTIONLIST_CACHE_TTL_SEC > 0
        if list_cache_on:
            cached = _auctionlist_cache.get(list_key)
            if cached is not None:
                return Response(content=cached, media_type="application/json")

        async def _load_auctionlist() -> bytes:
            if list_cache_on:
                again = _auctionlist_cache.get(list_key)
                if again is not None:
                    return again
            where: dict = {bound_arg: aid_int}
            if not is_admin:
                where["IsTest"] = False
            if status:
                where["Status"] = status
            local_order_by = order_by
            if sort:
                local_order_by = (
                    "EndTime" if (status and sort in ("ending", "ending_soon")) else AUCTION_SORTS[sort]
                )
            elif status:
                local_order_by = "EndTime"
            rows = await run_in_threadpool(query_view, view, where, local_order_by, 200)
            raw_bytes = fast_json_bytes(rows)
            if list_cache_on:
                _auctionlist_cache.set(list_key, raw_bytes)
            return raw_bytes

        if list_cache_on:
            raw = await _public_sf.do(("auctionlist", list_key), _load_auctionlist)
        else:
            raw = await _load_auctionlist()
        return Response(content=raw, media_type="application/json")

    if method in ("bids", "comments", "images", "specs"):
        child_ver_tag = _child_ver_tag(method, aid_int) if (settings.ENABLE_TTL_CACHE and method in _CHILD_CACHE_METHODS) else None
        if settings.ENABLE_TTL_CACHE and method in _CHILD_CACHE_METHODS:
            cached = _public_child_cache.get((method, aid_int, is_admin))
            if cached is not None and cached[0] == child_ver_tag:
                return Response(content=cached[1], media_type="application/json")
        rt_ver_tag = (
            _rt_ver_tag(method, aid_int)
            if (settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0 and method in _REALTIME_CHILD_METHODS)
            else None
        )
        if settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0 and method in _REALTIME_CHILD_METHODS:
            cached = _realtime_child_cache.get((method, aid_int, is_admin))
            if cached is not None and cached[0] == rt_ver_tag:
                return Response(content=cached[1], media_type="application/json")
        async def _load_child() -> bytes:
            if settings.ENABLE_TTL_CACHE and method in _CHILD_CACHE_METHODS:
                again = _public_child_cache.get((method, aid_int, is_admin))
                if again is not None and again[0] == child_ver_tag:
                    return again[1]
            if settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0 and method in _REALTIME_CHILD_METHODS:
                again_rt = _realtime_child_cache.get((method, aid_int, is_admin))
                if again_rt is not None and again_rt[0] == rt_ver_tag:
                    return again_rt[1]
            rows = await run_in_threadpool(query_public_child, view, aid_int, order_by, 200, not is_admin)
            raw_bytes = fast_json_bytes(rows)
            if settings.ENABLE_TTL_CACHE and method in _CHILD_CACHE_METHODS:
                _public_child_cache.set((method, aid_int, is_admin), (child_ver_tag, raw_bytes))
            elif settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0 and method in _REALTIME_CHILD_METHODS:
                _realtime_child_cache.set((method, aid_int, is_admin), (rt_ver_tag, raw_bytes))
            return raw_bytes

        if settings.ENABLE_TTL_CACHE and method in _CHILD_CACHE_METHODS:
            raw = await _public_sf.do(("child", method, aid_int, is_admin, child_ver_tag), _load_child)
            return Response(content=raw, media_type="application/json")
        if settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0 and method in _REALTIME_CHILD_METHODS:
            raw = await _public_sf.do(("rt_child", method, aid_int, is_admin, rt_ver_tag), _load_child)
            return Response(content=raw, media_type="application/json")
        return Response(content=await _load_child(), media_type="application/json")

    if method == "auction":
        detail_ver_tag = _detail_ver_tag(aid_int)
        detail_key = (aid_int, is_admin)
        detail_cache_on = settings.ENABLE_TTL_CACHE and settings.DETAIL_CACHE_TTL_SEC > 0
        if detail_cache_on:
            cached = _auction_detail_cache.get(detail_key)
            if cached is not None and cached[0] == detail_ver_tag:
                return Response(content=cached[1], media_type="application/json")

        async def _load_auction() -> bytes:
            if detail_cache_on:
                again = _auction_detail_cache.get(detail_key)
                if again is not None and again[0] == detail_ver_tag:
                    return again[1]
            where = {bound_arg: aid_int}
            rows = await run_in_threadpool(query_view, view, where, order_by, 1)
            if not rows or (not is_admin and rows[0].get("IsTest")):
                raise AppError(404, "資料不存在")
            raw_bytes = fast_json_bytes(rows[0])
            if detail_cache_on:
                _auction_detail_cache.set(detail_key, (detail_ver_tag, raw_bytes))
            return raw_bytes

        if detail_cache_on:
            raw = await _public_sf.do(("auction", aid_int, is_admin, detail_ver_tag), _load_auction)
        else:
            raw = await _load_auction()
        return Response(content=raw, media_type="application/json")

    where = {bound_arg: aid_int}
    rows = await run_in_threadpool(query_view, view, where, order_by, 1 if single else 200)
    if single:
        if not rows:
            raise AppError(404, "資料不存在")
        return fast_json_response(rows[0])
    if settings.ENABLE_TTL_CACHE and method in _STATIC_METHODS:
        raw = fast_json_bytes(rows)
        _public_static_cache.set((method, aid_int), raw)
        return Response(content=raw, media_type="application/json")
    return fast_json_response(rows)
