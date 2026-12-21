"""管理員後台（RBAC：Role = Admin 才能呼叫）"""
from fastapi import APIRouter, Depends, Path

from ..core.bid_gate import bid_gate
from ..core.db import call_sp_one, fast_json_response, query_view
from ..core.security import invalidate_member_cache, require_admin
from ..core.shm_gate import shm_hub
from .auctions import invalidate_compat_cache
from .public import (
    invalidate_auction_detail_cache,
    invalidate_auctionlist_cache,
    invalidate_public_child_cache,
)
from ..schemas import (
    AuctionPauseIn,
    HideCommentIn,
    MemberUpdateIn,
    ResolveReportIn,
    ReviewImageIn,
    TestTimingIn,
)

router = APIRouter(prefix="/admin", tags=["管理員"], dependencies=[Depends(require_admin)])


@router.get("/images/pending", summary="待審核圖片")
def pending_images():
    return fast_json_response(query_view("vd_admin_pending_image", None, "CreatedAt, ImageID"))


@router.post("/images/{image_id}/review", summary="審核圖片")
def review_image(body: ReviewImageIn, image_id: int = Path(ge=1), admin: dict = Depends(require_admin)):
    res = call_sp_one(
        "sp_ReviewImage",
        ImageID=image_id,
        AdminID=admin["MemberID"],
        Approve=body.approve,
        Reason=body.reason,
    )
    invalidate_auctionlist_cache()
    invalidate_public_child_cache(method="images")
    if shm_hub is not None:
        shm_hub.bump_global_image_version()
        shm_hub.bump_list_version()
    return res


@router.get("/reports", summary="檢舉 / 申訴列表")
def reports():
    return fast_json_response(query_view("vd_admin_report", None, "CASE WHEN Status = 'Open' THEN 0 ELSE 1 END, ReportID DESC"))


@router.post("/reports/{report_id}/resolve", summary="處理檢舉")
def resolve_report(body: ResolveReportIn, report_id: int = Path(ge=1), admin: dict = Depends(require_admin)):
    return call_sp_one("sp_ResolveReport", ReportID=report_id, AdminID=admin["MemberID"], Status=body.status,
                       Resolution=body.resolution.strip(), MarkAbandoned=body.mark_abandoned)


@router.post("/comments/{comment_id}/hide", summary="隱藏留言（留言數仍保留）")
def hide_comment(body: HideCommentIn, comment_id: int = Path(ge=1), admin: dict = Depends(require_admin)):
    res = call_sp_one("sp_HideComment", CommentID=comment_id, AdminID=admin["MemberID"], Reason=body.reason.strip())
    invalidate_public_child_cache(method="comments")
    invalidate_auction_detail_cache()
    if shm_hub is not None:
        shm_hub.bump_global_comment_version()
    return res


@router.patch("/members/{member_id}", summary="更新會員狀態（停權／復權）與／或角色（Admin / Member）")
def update_member(
    body: MemberUpdateIn,
    member_id: int = Path(ge=1),
    admin: dict = Depends(require_admin),
):
    res: dict = {"MemberID": member_id}
    if body.role_id is not None:
        res.update(call_sp_one("sp_SetMemberRole", MemberID=member_id, AdminID=admin["MemberID"], RoleID=body.role_id))
    if body.status is not None:
        res.update(call_sp_one("sp_SetMemberStatus", MemberID=member_id, AdminID=admin["MemberID"], Status=body.status))
    invalidate_member_cache(member_id)
    return res


@router.get("/auctions", summary="所有拍賣與測試商品管理（含暫停競標狀態）")
def admin_auctions():
    return fast_json_response(query_view("vd_admin_auction", None, "IsTest DESC, aid DESC"))


@router.post("/auctions/{aid}/bidding-pause", summary="暫停 / 恢復競標服務（及設定測試用商品）")
def set_auction_bidding_pause(
    body: AuctionPauseIn,
    aid: int = Path(ge=1),
    admin: dict = Depends(require_admin),
):
    res = call_sp_one(
        "sp_SetAuctionBiddingPaused",
        AuctionID=aid,
        AdminID=admin["MemberID"],
        BiddingPaused=body.bidding_paused,
        IsTest=body.is_test,
    )
    invalidate_compat_cache(aid)
    bid_gate.invalidate(aid)
    invalidate_auction_detail_cache(aid)
    invalidate_auctionlist_cache()
    invalidate_public_child_cache(aid=aid)
    return res


@router.post("/auctions/{aid}/test-timing", summary="調整測試用商品倒數時間（僅供測試／壓測）")
def set_test_auction_timing(
    body: TestTimingIn,
    aid: int = Path(ge=1),
    admin: dict = Depends(require_admin),
):
    res = call_sp_one(
        "sp_SetTestAuctionTiming",
        AuctionID=aid,
        AdminID=admin["MemberID"],
        MillisecondsFromNow=body.milliseconds_from_now,
    )
    bid_gate.invalidate(aid)
    invalidate_auction_detail_cache(aid)
    invalidate_auctionlist_cache()
    return res


@router.get("/auctions/{aid}/deadline-snapshot", summary="取得拍賣截標與出價一致性快照（Admin）")
def auction_deadline_snapshot(aid: int = Path(ge=1), admin: dict = Depends(require_admin)):
    return call_sp_one("sp_GetAuctionDeadlineSnapshot", AuctionID=aid, AdminID=admin["MemberID"])


@router.get("/perf/invariants", summary="檢查全域拍賣/出價/交易帳務不變量（Admin）")
def verify_perf_invariants(admin: dict = Depends(require_admin)):
    return call_sp_one("sp_VerifyPerfInvariants", AdminID=admin["MemberID"])
