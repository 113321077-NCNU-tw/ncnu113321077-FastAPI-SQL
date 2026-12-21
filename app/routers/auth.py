"""會員註冊 / 登入 / 登出 / 目前登入者"""
from fastapi import APIRouter, Depends, Request, Response

from ..core.config import settings
from ..core.db import call_sp, call_sp_one, fast_json_response
from ..core.errors import AppError
from ..core.security import (client_ip, create_access_token, get_current_member, hash_password,
                             login_throttle, verify_password)
from ..schemas import LoginIn, RegisterIn

router = APIRouter(prefix="/auth", tags=["會員"])


@router.post("/register", status_code=201, summary="註冊")
def register(body: RegisterIn, request: Request):
    row = call_sp_one(
        "sp_RegisterMember",
        Account=body.account,
        Email=body.email.lower(),
        DisplayName=body.display_name.strip(),
        PasswordHash=hash_password(body.password),
        ClientIP=client_ip(request),
    )
    return {"MemberID": row["MemberID"], "message": "註冊成功，請登入"}


@router.post("/login", summary="登入（成功後設定 HttpOnly cookie）")
def login(body: LoginIn, request: Request, response: Response):
    ip = client_ip(request) or "unknown"
    login_throttle.check(ip)

    member = call_sp_one("sp_GetMemberForLogin", Account=body.account)
    if not verify_password(body.password, member.get("PasswordHash")):
        login_throttle.fail(ip)
        call_sp("sp_RecordLogin", MemberID=member.get("MemberID"), Account=body.account[:30], Success=False, ClientIP=ip)
        raise AppError(401, "帳號或密碼錯誤")          # 不區分「帳號不存在」與「密碼錯」
    if member["Status"] != "Active":
        raise AppError(403, "帳號已停權")

    login_throttle.reset(ip)
    call_sp("sp_RecordLogin", MemberID=member["MemberID"], Account=member["Account"], Success=True, ClientIP=ip)
    token = create_access_token(member["MemberID"], member["RoleName"])
    response.set_cookie(
        settings.AUTH_COOKIE_NAME, token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,                      # JavaScript 讀不到 → XSS 偷不走 token
        secure=settings.AUTH_COOKIE_SECURE,  # https 部署時設 true
        samesite="lax",                      # 其他網站發起的 POST 不會帶 cookie → 降低 CSRF
        path="/",
    )
    return {
        "MemberID": member["MemberID"],
        "Account": member["Account"],
        "DisplayName": member["DisplayName"],
        "RoleName": member["RoleName"],
        # 給 Swagger / Postman 等 API 工具用（Authorize → Bearer）；網頁前端只用 cookie，不保存它
        "access_token": token,
        "token_type": "bearer",
    }


@router.post("/logout", summary="登出")
def logout(response: Response):
    response.delete_cookie(settings.AUTH_COOKIE_NAME, path="/")
    return {"message": "已登出"}


@router.get("/me", summary="目前登入者")
async def me(member: dict = Depends(get_current_member)):
    return fast_json_response(member)
