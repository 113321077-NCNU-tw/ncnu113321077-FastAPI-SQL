"""「我的」資料：一律用 JWT 中的 MemberID 查詢，不接受網址傳入會員編號 → 防 BOLA（越權讀取）"""
import json

from fastapi import APIRouter, Depends, Path, Query

from ..core.db import call_sp_one, fast_json_response, query_view
from ..core.security import get_current_member
from ..schemas import DeviceIn

router = APIRouter(prefix="/me", tags=["我的"])


@router.get("/listings", summary="我刊登的拍賣")
def my_listings(member: dict = Depends(get_current_member)):
    return fast_json_response(query_view("vd_my_listing", {"mid": member["MemberID"]}, "aid DESC"))


@router.get("/bids", summary="我參與出價的拍賣")
def my_bids(member: dict = Depends(get_current_member)):
    return fast_json_response(query_view("vd_my_bidding", {"mid": member["MemberID"]}, "EndTime DESC"))


@router.get("/bid-failures", summary="我在競標中因落後或被大幅跳價超越而失敗的紀錄")
def my_bid_failures(
    aid: int | None = Query(None, ge=1, description="篩選特定拍賣編號"),
    member: dict = Depends(get_current_member),
):
    where: dict = {"mid": member["MemberID"]}
    if aid is not None:
        where["aid"] = aid
    return fast_json_response(query_view("vd_my_bid_failure", where, "FailureID DESC"))


@router.get("/deals", summary="我的交易紀錄（買方或賣方）")
def my_deals(member: dict = Depends(get_current_member)):
    mid = member["MemberID"]
    sold = [dict(r, MyRole="Seller") for r in query_view("vd_my_deal", {"SellerID": mid}, "DealID DESC")]
    bought = [dict(r, MyRole="Buyer") for r in query_view("vd_my_deal", {"BuyerID": mid}, "DealID DESC")]
    return fast_json_response(sorted(sold + bought, key=lambda r: r["DealID"], reverse=True))


@router.get("/devices", summary="我的設備")
def my_devices(member: dict = Depends(get_current_member)):
    return fast_json_response(query_view("vd_my_device", {"mid": member["MemberID"]}, "DeviceID"))


@router.post("/devices", status_code=201, summary="新增設備（相容性檢查用）")
def create_device(body: DeviceIn, member: dict = Depends(get_current_member)):
    specs = json.dumps([s.model_dump() for s in body.specs], ensure_ascii=False)
    return call_sp_one("sp_CreateDevice", MemberID=member["MemberID"], CategoryID=body.category_id,
                       Name=body.name.strip(), SpecsJson=specs)


@router.delete("/devices/{device_id}", summary="刪除設備")
def delete_device(device_id: int = Path(ge=1), member: dict = Depends(get_current_member)):
    return call_sp_one("sp_DeleteDevice", DeviceID=device_id, MemberID=member["MemberID"])
