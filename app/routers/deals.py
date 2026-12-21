"""交易（得標後）：賣家確認完成 / 得標者棄標"""
from fastapi import APIRouter, Depends, Path, Request

from ..core.db import call_sp_one
from ..core.security import client_ip, get_current_member
from ..schemas import AbandonIn

router = APIRouter(prefix="/deals", tags=["交易"])


@router.post("/{deal_id}/complete", summary="賣家確認交易完成")
def complete_deal(request: Request, deal_id: int = Path(ge=1), member: dict = Depends(get_current_member)):
    return call_sp_one("sp_CompleteDeal", DealID=deal_id, MemberID=member["MemberID"], ClientIP=client_ip(request))


@router.post("/{deal_id}/abandon", summary="得標者棄標（會公開記錄在信用紀錄）")
def abandon_deal(body: AbandonIn, request: Request, deal_id: int = Path(ge=1),
                 member: dict = Depends(get_current_member)):
    return call_sp_one("sp_AbandonDeal", DealID=deal_id, MemberID=member["MemberID"],
                       Reason=body.reason.strip(), ClientIP=client_ip(request))
